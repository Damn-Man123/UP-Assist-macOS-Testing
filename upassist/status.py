"""Shared user-safe status categories and errors."""
from enum import StrEnum


class Status(StrEnum):
    DISCONNECTED = "Disconnected"
    CONNECTING = "Connecting"
    CONNECTED = "Connected"
    TEMPORARY = "Connected — Session Only"
    INVALID = "Invalid API Key"
    AUTH = "Authentication Failed"
    BILLING = "Insufficient Credits"
    DENIED = "Model Access Denied"
    MODEL_UNAVAILABLE = "Model Unavailable"
    UNSUPPORTED_IMAGE = "Unsupported Image Input"
    OVERLOAD = "Service Overloaded"
    API_VERSION = "API Compatibility Error"
    QUOTA_EXHAUSTED = "Quota Exhausted"
    RATE = "Rate Limit Exceeded"
    QUOTA = "Daily Quota Exceeded"
    TIMEOUT = "Request Timeout"
    UNVERIFIED = "Unverified"
    ENDPOINT = "Incorrect Endpoint"
    LOCAL = "Local Server Offline"
    SUBSCRIPTION = "Subscription Restriction"
    NETWORK = "Network Error"
    UNAVAILABLE = "Provider Temporarily Unavailable"
    OUTPUT_LIMIT = "Output Limit Reached"
    CANCELLED = "Request Cancelled"
    STORAGE = "Credential Storage Error"
    EMPTY = "Empty Response"
    FAILED = "Request Failed"


class Problem(Exception):
    """Only fixed, user-safe messages may be passed here."""
    def __init__(self, message, category=Status.FAILED):
        super().__init__(message)
        self.category = category
        self.scope = "model" if category in (Status.MODEL_UNAVAILABLE, Status.UNSUPPORTED_IMAGE,
                                              Status.EMPTY, Status.DENIED) else "request"
        self.retry_after = None
        self.provider_code = None
