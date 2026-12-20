"""Fixed service roots, endpoint-bound profile identities and wire protocols."""
from dataclasses import dataclass, replace
from hashlib import sha256
from ipaddress import ip_address
import re
from urllib.parse import urlsplit

from .providers_constants import CLAUDE, GEMINI, OPEN
from .status import Problem, Status

ZEN, GO = "OpenCode Zen", "OpenCode Go"
OLLAMA, LM = "Ollama", "LM Studio"
ROUTER, QWEN, CUSTOM = "OpenRouter", "Alibaba Cloud Qwen", "Custom OpenAI-compatible"
CHAT, RESP, MSG, GEN, LOCAL = "chat-completions", "responses", "messages", "generate-content", "ollama"
CONSOLE = "https://opencode.ai/console/api/v1/models"
NATIVE = {CHAT: "/openai/v1", RESP: "/openai/v1", MSG: "/anthropic/v1", GEN: "/google/v1beta"}
SDK_PROVIDERS = (OPEN, CLAUDE, GEMINI)


@dataclass(frozen=True)
class Provider:
    root: str
    protocol: str = CHAT
    listing: str = "/models"
    module: str = ""
    prefixes: tuple = ()
    header: str = "Authorization"
    local: bool = False
    limit_field: str = "max_tokens"

    @property
    def generation(self):
        return {RESP: "responses", MSG: "messages", GEN: "models/{model}:generateContent",
                CHAT: "chat/completions", LOCAL: "chat"}[self.protocol]


REGISTRY = {
    OPEN: Provider("https://api.openai.com/v1", RESP, module="openai",
                   prefixes=("sk-proj-", "sk-svcacct-")),
    CLAUDE: Provider("https://api.anthropic.com/v1", MSG, module="anthropic",
                     prefixes=("sk-ant-",), header="x-api-key"),
    GEMINI: Provider("https://generativelanguage.googleapis.com", GEN, module="google.genai",
                     prefixes=("AIza", "AQ."), header="x-goog-api-key"),
    ZEN: Provider("https://opencode.ai/inference", "console", CONSOLE),
    GO: Provider("https://opencode.ai/inference/go", "console", CONSOLE),
    ROUTER: Provider("https://openrouter.ai/api/v1"),
    "DeepSeek": Provider("https://api.deepseek.com"),
    "Groq": Provider("https://api.groq.com/openai/v1", limit_field="max_completion_tokens"),
    "Mistral AI": Provider("https://api.mistral.ai/v1"),
    "xAI Grok": Provider("https://api.grok.com/v1", RESP, "/language-models"),
    "Together AI": Provider("https://api.together.ai/v1"),
    "Fireworks AI": Provider("https://api.fireworks.ai/inference/v1", listing=""),
    "Cerebras": Provider("https://api.cerebras.ai/v1", limit_field="max_completion_tokens"),
    "NVIDIA NIM": Provider("https://integrate.api.nvidia.com/v1"),
    QWEN: Provider("", listing=""),
    "Moonshot AI Kimi": Provider("https://api.moonshot.ai/v1"),
    "Zhipu AI / Z.ai": Provider("https://api.z.ai/api/paas/v4", listing=""),
    OLLAMA: Provider("http://127.0.0.1:11434/api", LOCAL, "/tags", local=True),
    LM: Provider("http://127.0.0.1:1234/v1", local=True),
    CUSTOM: Provider(""),
}
SECRET_MARKER = re.compile(r"(?:^|[/ ])sk-|oc_sk_|AIza|AQ\.|gsk_|nvapi-|xai-|Bearer\s", re.I)


def endpoint(value):
    """Return a canonical base URL and whether it targets a literal loopback service."""
    error = Problem("Use an HTTPS base URL without credentials, query or fragment. "
                    "HTTP is allowed only on loopback.", Status.ENDPOINT)
    if (not isinstance(value, str) or not 1 <= len(value) <= 512 or
            re.search(r"[^\x21-\x7e]|[\\%?#@]", value) or SECRET_MARKER.search(value)):
        raise error
    try:
        url = urlsplit(value)
        host, port = url.hostname or "", url.port
    except ValueError:
        raise error from None
    if (not host or port == 0 or url.netloc.endswith(":") or
            not re.fullmatch(r"[/A-Za-z0-9_.~-]*", url.path) or
            any(part in (".", "..") for part in url.path.split("/"))):
        raise error
    try:
        addr = ip_address(host)
        local = addr.is_loopback
        host = f"[{addr}]" if addr.version == 6 else str(addr)
    except ValueError:
        local = host == "localhost"
        if not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", p)
                   for p in host.split(".")):
            raise error
    if url.scheme != "https" and not (local and url.scheme == "http"):
        raise error
    return url.scheme + "://" + host + (f":{port}" if port else "") + url.path.rstrip("/"), local


def identifier(name):
    return (isinstance(name, str) and bool(re.fullmatch(r"[A-Za-z0-9_][\w.:/+@-]{0,199}", name, re.ASCII))
            and not SECRET_MARKER.search(name) and ".." not in name and "//" not in name)


@dataclass(frozen=True)
class Profile:
    service: str
    name: str = ""
    url: str = ""

    @property
    def spec(self):
        spec = REGISTRY[self.service]
        if not self.url and spec.root:
            return spec
        root, local = endpoint(self.url)
        if self.service == QWEN:
            if not re.fullmatch(r"https://[a-z0-9-]+\.(ap-southeast-1|cn-beijing)\.maas\.aliyuncs\.com/compatible-mode/v1", root):
                raise Problem("Enter the Singapore or Beijing Model Studio workspace base URL.", Status.ENDPOINT)
        elif self.service != CUSTOM and not (spec.local and local):
            raise Problem("This service has a fixed endpoint.", Status.ENDPOINT)
        return replace(spec, root=root, local=local)

    @property
    def identity(self):
        root = self.spec.root
        if not self.name and not self.url:
            return self.service
        if (not re.fullmatch(r"[\w .()-]{1,40}", self.name) or SECRET_MARKER.search(self.name)
                or not self.name.strip()):
            raise Problem("Use a short profile name without credentials or special characters.")
        return "cfg-" + sha256(f"{self.service}\n{root}\n{self.name}".encode()).hexdigest()[:32]

    @property
    def title(self):
        return self.name + " / " + self.service if self.name else self.service

    @property
    def destination(self):
        return f"{self.title} ({urlsplit(self.spec.root).netloc})"


def profile_id(value):
    return isinstance(value, str) and (value in REGISTRY or bool(re.fullmatch("cfg-[0-9a-f]{32}", value)))


def load_profiles(data):
    profiles = {}
    if isinstance(data, dict):
        for identity, row in list(data.items())[:64]:
            try:
                profile = Profile(**row)
                if profile.name and profile.identity == identity:
                    profiles[identity] = profile
            except (KeyError, TypeError, ValueError, Problem):
                continue
    return profiles
