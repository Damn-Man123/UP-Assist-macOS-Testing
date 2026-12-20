"""Offline integrity, UI, recovery and contract regressions for v1.2.0."""
import asyncio
import json
from pathlib import Path
import socket
import unittest
from unittest.mock import MagicMock, patch
from uuid import uuid4

import httpx
from PySide6.QtCore import Qt
from PySide6.QtGui import QTextCursor, QTextTable
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox, QTabWidget

from upassist import providers as p
from upassist.formulas import formula
from upassist.history import Archive
from upassist.model_selection import choose_model, record_failure, record_success
from upassist.rendering import Code, Prose, math_markup, sections
from upassist.responses import Diagnostics, UsageTracker, current_diag, parse, request_scope
from upassist.settings import Settings
from upassist.status import Status
from upassist.system import Preferences, Session
from upassist.window import Window

app = QApplication.instance() or QApplication([])
FAKE = "sk-proj-"+uuid4().hex
BACKTICK = chr(96)
FENCE = BACKTICK * 3


class Integrity(unittest.TestCase):
    def test_all_providers_preserve_fragment_order_whitespace_and_no_reasoning(self):
        parts = ["  C+", "+\n", "   ", "  a", "\n\n"]
        for protocol, data in [
            ("gemini", {"candidates": [{"finishReason":"STOP", "content":{"parts":
                [{"text":"secret","thought":True}] + [{"text":s} for s in parts]}}]}),
            ("anthropic", {"stop_reason":"end_turn", "content":[{"type":"thinking","text":"secret"}]
                           + [{"type":"text","text":s} for s in parts]}),
            ("openai", {"status":"completed","output":[{"type":"reasoning","text":"secret"},
                        {"type":"message","content":[{"type":"text","text":s} for s in parts]}]})]:
            d = Diagnostics("test")
            self.assertEqual(parse(protocol, data, d).text, "".join(parts))
            self.assertEqual(d.visible, len("".join(parts)))
            self.assertEqual(d.completeness, "Normal provider stop")
            self.assertFalse(d.continuable)

    def test_candidates_and_malformed_fragments(self):
        data = {"candidates":[{"finishReason":"OTHER"}, {"finishReason":"STOP",
                "content":{"parts":[{"text":"start"},None,{"text":" end"}]}},
                {"content":{"parts":[{"text":"different"}]}}]}
        result = parse("gemini", data)
        self.assertEqual(result.text, "start end")
        self.assertIn("unreadable", result.notice)

    def test_partial_stop_reasons(self):
        for status in ("incomplete","in_progress","cancelled","failed"):
            d = Diagnostics(p.OPEN)
            result = parse("openai", {"status":status, "output_text":"partial"}, d)
            self.assertTrue(result.notice)
            self.assertEqual(d.continuable, status == "incomplete")
            self.assertEqual(result.text, "partial")

    def test_classification_and_guidance(self):
        for code, message, kind, scope in [
            (429,"quota exceeded requestsPerMinute",Status.RATE,"provider"),
            (429,"Quota exceeded RequestsPerDay",Status.QUOTA,"provider"),
            (429,"quota exceeded",Status.QUOTA_EXHAUSTED,"provider"),
            (503,"This model is overloaded",Status.OVERLOAD,"model"),
            (503,"Service Unavailable",Status.UNAVAILABLE,"provider"),
            (400,"invalid image",Status.FAILED,"request"),
            (400,"unknown field",Status.API_VERSION,"request"),
            (404,"model not found for API version",Status.API_VERSION,"model"),
            (504,"DEADLINE_EXCEEDED",Status.TIMEOUT,"request")]:
            exc = Exception(message+" "+FAKE)
            exc.response = httpx.Response(code, headers={"Retry-After":"41"})
            issue = p.provider_problem(exc)
            self.assertEqual((issue.category, issue.scope), (kind, scope))
            if code in (429,503):
                self.assertEqual(issue.retry_after, 41)
            self.assertNotIn(FAKE,str(issue))

    def test_model_recency_cost_latency_and_eligibility(self):
        rows = [dict(id="gpt-hidden",accessible=False),dict(id="gpt-a",pricing={
            "input_usd_per_million":3,"output_usd_per_million":15}),dict(id="gpt-b",pricing={
            "input_usd_per_million":1,"output_usd_per_million":1})]
        models = p.discover(p.OPEN, rows)
        self.assertEqual(len(models),2)
        self.assertEqual(choose_model(p.OPEN,models)[0].name,"gpt-b")
        health = {}
        record_success(health,p.OPEN,"gpt-b",now=1,duration=90)
        record_success(health,p.OPEN,"gpt-a",now=1e6,duration=1)
        self.assertEqual(choose_model(p.OPEN,models,health,now=1e6)[0].name,"gpt-a")
        record_failure(health,p.OPEN,"gpt-a",Status.OVERLOAD,now=1e6,retry_after=120)
        self.assertEqual(choose_model(p.OPEN,models,health,now=1e6+100)[0].name,"gpt-b")

    def test_usage_no_stale_values(self):
        tracker = UsageTracker()
        tracker.record(Diagnostics(p.OPEN,input_tokens=0,output_tokens=6),True)
        tracker.record(Diagnostics(p.GEMINI,input_tokens=4),True)
        tracker.record(Diagnostics(p.OPEN),False)
        self.assertEqual(tracker.by_provider[p.OPEN],[1,1,0,6])
        self.assertEqual(tracker.by_provider[p.GEMINI],[1,0,4,None])
        self.assertIsNone(tracker.last_input_tokens)
        self.assertIn("Last output tokens: Unavailable",tracker.summary_text())

    def test_math_and_currency(self):
        for expr in (r"\frac{1}{2}",r"\int_0^1 x^2\,dx",r"\Pr(A\mid B)",
                     r"\sqrt{\sum_{k=1}^n k}",r"\begin{bmatrix}1&2\\3&4\end{bmatrix}",
                     r"\lim_{x\to 0}\frac{\sin x}{x}"):
            im = formula(expr, False, True)
            self.assertIsNotNone(im,expr)
            self.assertTrue(any(im.constBits()))
        self.assertIsNone(formula(r"\input{localfile}",False,True))
        raw = "Pay $5 and $10. "+BACKTICK+"$x$"+BACKTICK
        self.assertEqual(math_markup(raw, False), (raw,{}))
        self.assertEqual(len(math_markup(r"$x$ $$y^2$$ \(z\) \[\pi\]",True)[1]),4)

    def test_code_sources(self):
        raw = "\t<q> && a++\r\n  $HOME\\path  \r\n"
        for language in ("c","c++","python","javascript","html","css","powershell","bash","sql","text"):
            chunks = list(sections(FENCE+language+"\r\n"+raw+FENCE))
            self.assertEqual(chunks,[(language,raw)])
            block = Code(language,raw,False)
            with patch("upassist.rendering.QApplication.clipboard") as clip:
                block.copy.click()
                clip.return_value.setText.assert_called_once_with(raw)
            if language != "text":
                block.highlight.rehighlight()
                self.assertTrue(block.view.document().begin().layout().formats())
            block.deleteLater()

    def test_packaging(self):
        builder = Path("build_app.py").read_text("utf8")
        for mod in ("win32cred","win32timezone","win32api","keyring.backends.macOS"):
            self.assertIn('"--hidden-import", "'+mod+'"',builder)
        self.assertIn("--check-credentials",builder)


class Contracts(unittest.IsolatedAsyncioTestCase):
    async def test_google_sdk_error_no_retry(self):
        attempts = []
        async def intercept(client, request, *args, **kwargs):
            body = json.loads(request.content)
            attempts.append(body)
            self.assertEqual(body["generationConfig"]["maxOutputTokens"],8192)
            self.assertIn("/v1beta/models/gemini-test:generateContent",str(request.url))
            self.assertEqual(body["contents"][-1]["parts"][-1]["inlineData"]["data"],"cG5n")
            return httpx.Response(429,request=request,json={"error":{"code":429,
                "status":"RESOURCE_EXHAUSTED","message":"quota exceeded per minute",
                "details":[{"retryDelay":"27s"}]}})
        d = Diagnostics(p.GEMINI)
        with patch.object(socket.socket,"connect",side_effect=AssertionError), \
             patch.object(httpx.AsyncClient,"send",intercept), request_scope(d,{}):
            with self.assertRaises(Exception) as caught:
                await p.call(p.GEMINI,"AIza"+uuid4().hex,"gemini-test",[],"mock",b"png")
        issue = p.provider_problem(caught.exception)
        self.assertEqual((issue.category,issue.retry_after,d.http_status),(Status.RATE,27,429))
        self.assertEqual(len(attempts),1)


class Desktop(unittest.TestCase):
    def setUp(self):
        self.prefs = Preferences(Path(".work")/(uuid4().hex+".json"))
        self.calls = []
        self.answer = "Answer"
        async def fake(*args):
            self.calls.append(args)
            if isinstance(self.answer,Exception):
                raise self.answer
            return parse("openai",dict(output_text=self.answer,
                status="incomplete" if self.answer=="partial" else "completed"),current_diag.get()).text
        self.w = Window(self.prefs,MagicMock(),fake,MagicMock())
        self.w.session = Session(p.OPEN,FAKE)
        self.w.catalog = [p.Model("gpt-test",True)]
        self.w.models.addItem("gpt-test",self.w.catalog[0])
        self.w.workspace()
        self.w.show()
        QTest.qWait(25)

    def tearDown(self):
        self.w.close()
        self.w.deleteLater()
        app.processEvents()
        for path in (self.prefs.path,self.w.archive.path,self.w.archive.backup):
            path.unlink(missing_ok=True)

    def wait(self):
        for _ in range(300):
            QTest.qWait(10)
            if not self.w.job:
                return
        self.fail("Timeout")

    def send(self, text):
        self.w.editor.setPlainText(text)
        self.w.submit.click()
        self.wait()

    def test_real_list_structure_and_boundaries(self):
        w = self.w
        answer = "## Calculator\n1. Add\n2. Subtract\n   - nested\n3. Multiply\n4. Divide"
        w.append_history("C++",answer)
        w.append_history("next", "- One\n- Two")
        QTest.qWait(120)
        docs = w.transcript.findChildren(Prose)
        self.assertEqual(len(docs),4)
        self.assertIsNone(docs[2].document().begin().textList())
        self.assertEqual(docs[2].toPlainText(),"next")
        for i, count in ((1,5),(3,2)):
            b = docs[i].document().begin()
            entries = []
            while b.isValid():
                if b.textList():
                    entries.append(b.text())
                    self.assertTrue(b.text().strip())
                b = b.next()
            self.assertEqual(len(entries),count)
        self.assertIn("nested",docs[1].toPlainText())
        self.assertLess(docs[1].geometry().bottom(),docs[2].geometry().top())

    def test_table_math_copy_and_unsafe_text(self):
        self.answer = ("**bold** *italic* `literal` សួស្តី\n\n| A | B |\n| --- | --- |\n| 1 | 2 |\n\n"
                       r"$\frac{a}{b}$ <script>evil()</script> ![bad](file:///secret)")
        self.send("raw")
        view = self.w.transcript.findChildren(Prose)[-1]
        self.assertIn("សួស្តី",view.toPlainText())
        self.assertTrue(any(isinstance(t,QTextTable) for t in view.document().rootFrame().childFrames()))
        self.assertEqual(len(view.images),1)
        self.assertFalse(view.openExternalLinks())
        self.assertIsNone(view.loadResource(2,"file:///secret"))
        with patch("upassist.window.QApplication.clipboard") as clip:
            self.w.copy.click()
            clip.return_value.setText.assert_called_once_with(self.answer)

    def test_long_code_and_chat_width(self):
        w = self.w
        w.append_history("query","x"*2500+"\n"+FENCE+"js\n"+"y"*2000+"\n"+"line\n"*120+FENCE)
        for action in (w.toggle_size,w.showMaximized,w.showNormal):
            action()
            QTest.qWait(120)
            self.assertEqual(w.transcript.horizontalScrollBar().maximum(),0)
            view = w.transcript.findChildren(Prose)[-1]
            self.assertLessEqual(view.document().size().width(),view.width()+1)
            code = w.transcript.findChild(Code)
            self.assertGreater(code.view.horizontalScrollBar().maximum(),0)
            self.assertGreater(code.view.verticalScrollBar().maximum(),0)
            self.assertGreater(w.transcript.verticalScrollBar().maximum(),0)

    def test_settings_resize_and_scroll(self):
        s = Settings(self.w)
        s.show()
        tabs = s.findChild(QTabWidget)
        for height in (680,330,570,360):
            s.resize(510,height)
            QTest.qWait(40)
            self.assertEqual(s.height(),height)
            self.assertTrue(s.save_button.isVisible())
            self.assertLess(s.save_button.geometry().height(),height)
        for index in range(tabs.count()):
            tabs.setCurrentIndex(index)
            QTest.qWait(25)
            bar = tabs.currentWidget().verticalScrollBar()
            self.assertGreater(bar.maximum(),0)
            bar.setValue(bar.maximum())
            self.assertGreater(bar.value(),0)
        QTest.mouseClick(s.save_button,Qt.LeftButton)
        self.assertTrue(s.result())

    def test_partial_continuation_is_confirmed_only(self):
        self.answer="partial"
        self.send("ask")
        self.assertTrue(self.w.resume.isVisible())
        with patch.object(QMessageBox,"question",return_value=QMessageBox.No):
            self.w.resume.click()
        self.assertEqual(len(self.calls),1)
        self.answer="complete"
        with patch.object(QMessageBox,"question",return_value=QMessageBox.Yes):
            self.w.resume.click()
        self.wait()
        self.assertEqual(self.calls[-1][3][-1],("assistant","partial"))
        self.assertEqual(len(self.calls),2)
        self.assertFalse(self.w.resume.isVisible())

    def test_retained_failure_diagnostics_and_provider_scope(self):
        self.answer=p.provider_problem(httpx.ConnectError("private "+FAKE))
        self.send("confidential")
        self.assertFalse(self.prefs.model_health)
        self.assertEqual(self.w.editor.toPlainText(),"confidential")
        self.answer="visible answer"
        self.send("retry")
        dialog = Settings(self.w)
        self.assertEqual(dialog.reports.count(),2)
        dialog.reports.setCurrentIndex(1)
        report = dialog.diag_view.toPlainText()
        self.assertIn("Network Error",report)
        for text in [FAKE,"private","confidential","visible answer"]:
            self.assertNotIn(text,report)
        dialog.close()

    def test_history_round_trip_recovery_private_and_provider_switch(self):
        w = self.w
        w.toggle_history()
        self.send("session only")
        self.assertFalse(w.archive.path.exists())
        w.new.click()
        with patch.object(QMessageBox,"question",return_value=QMessageBox.Yes):
            w.sidebar.keep.click()
        self.answer="**Hi** $x$\n"+FENCE+"c\nint x;\n"+FENCE
        w.image=b"fake screenshot"
        self.send("saved "+FAKE)
        archive=Archive(Preferences(self.prefs.path))
        self.assertEqual(len(archive.records),1)
        self.assertEqual(archive.records[0]["turns"][0][2],self.answer)
        for file in (archive.path,archive.backup):
            self.assertNotIn(FAKE,file.read_text())
            self.assertNotIn("screenshot",file.read_text())
        archive.path.write_text("{")
        recovered=Archive(self.prefs)
        self.assertEqual(recovered.records,archive.records)
        w.reset()
        w.sidebar.private.click()
        self.send("private")
        self.assertNotIn("private",archive.backup.read_text())
        self.assertEqual(len(w.archive.records),2)
        w.reset()
        w.session=Session(p.GEMINI,"fake")
        w.sidebar.search.setText("saved")
        self.assertEqual(w.sidebar.list.count(),1)
        w.sidebar.list.setCurrentRow(0)
        w.sidebar.reopen()
        self.assertEqual(w.history[-1][1],self.answer)
        self.send("do not cross")
        self.assertEqual(len(self.calls),3)
        with patch.object(QMessageBox,"question",return_value=QMessageBox.Yes):
            w.sidebar.clear()
        self.assertFalse(archive.path.exists())
        self.assertFalse(archive.backup.exists())

    def test_higher_advertised_price_requires_confirmation(self):
        w = self.w
        w.catalog = [p.Model("gpt-a",False,cost=1),p.Model("gpt-b",True,cost=10)]
        w.models.clear()
        w.models.addItem("Auto (Recommended)", "Auto (Recommended)")
        for m in w.catalog:
            w.models.addItem(m.name,m)
        w.usage.set_active(p.OPEN,"gpt-a")
        w.image=b"temporary"
        self.send("review")
        self.assertFalse(self.calls)
        self.assertEqual(w.recommended,"gpt-b")
        w.suggest_btn.click()
        self.assertFalse(self.calls)
        w.submit.click()
        self.wait()
        self.assertEqual(self.calls[0][2],"gpt-b")
        self.assertEqual(self.calls[0][-1],b"temporary")

    def test_retry_after_session_gate_and_metadata(self):
        err = Exception("RESOURCE_EXHAUSTED rate limit")
        err.response = httpx.Response(429,headers={"Retry-After":"56"})
        self.answer=p.provider_problem(err)
        self.send("request")
        self.send("request")
        self.assertEqual(len(self.calls),1)
        self.assertIn("RESOURCE_EXHAUSTED",self.w.last_diag.report())
        self.assertEqual(self.w.last_diag.retry_after,56)
        self.assertFalse(self.prefs.model_health)

    def test_history_corruption_does_not_overwrite(self):
        w=self.w
        w.archive.path.write_text("{")
        bad=Archive(self.prefs)
        bad.enabled=True
        self.assertTrue(bad.blocked)
        with self.assertRaises(OSError):
            bad.append(p.OPEN,"gpt-test","q","a",FAKE)
        self.assertEqual(bad.path.read_text(),"{")
        bad.delete()
        self.assertFalse(bad.warning)

    def test_delete_one_and_export(self):
        w=self.w
        w.archive.enabled=True
        for question in ("first","second"):
            w.reset()
            self.send(question)
        w.toggle_history()
        w.sidebar.list.setCurrentRow(0)
        with patch("upassist.history.QInputDialog.getText",return_value=("new name",True)):
            w.sidebar.rename()
        self.assertEqual(Archive(self.prefs).records[0]["title"],"new name")
        w.sidebar.list.setCurrentRow(0)
        dest=self.prefs.path.with_suffix(".md")
        self.addCleanup(dest.unlink,missing_ok=True)
        with patch("upassist.history.QFileDialog.getSaveFileName",return_value=(str(dest),"")):
            w.sidebar.export()
        self.assertIn("second",dest.read_text())
        with patch.object(QMessageBox,"question",return_value=QMessageBox.Yes):
            w.sidebar.delete()
        self.assertEqual(len(Archive(self.prefs).records),1)
        self.assertFalse(w.archive.backup.exists())
