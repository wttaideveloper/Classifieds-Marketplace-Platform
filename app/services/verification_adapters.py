"""The code that talks to each verification vendor. A new vendor is one subclass added to ADAPTERS; its settings, credentials, scope,
checks, retries and audit are already handled by `verification_vendors`.

No real vendor is integrated: none has been chosen and we hold no API access to any. `sandbox` checks nothing and exists so the screens can be
built against every status.
"""
from dataclasses import dataclass, field
from uuid import uuid4

from app.core.config import settings

OUTCOMES = ("verified", "not_verified", "unable_to_verify", "error")


class VendorError(Exception):
    """A check or connection test that failed. The message is shown to the Super Admin, so it must hold no secret."""


@dataclass
class CheckRequest:
    credential_type: str
    credential_track: str | None
    data: dict = field(default_factory=dict)          # only the adapter's shared_fields


@dataclass
class CheckResult:
    status: str                                       # one of OUTCOMES
    reference_id: str | None = None
    summary: str | None = None                        # what may be kept and shown; never the vendor's raw answer


class VendorAdapter:
    key: str = ""
    label: str = ""
    modes: tuple[str, ...] = ("test", "production")
    fields: tuple[dict, ...] = ()                     # the settings form: {key, label, secret, required, choices?}
    shared_fields: tuple[str, ...] = ()               # the application fields that are sent to the vendor

    def available(self) -> bool:
        return True

    def test(self, config: dict, secrets: dict, mode: str) -> str:
        """Returns a short confirmation; raises VendorError."""
        raise VendorError("This vendor cannot be tested")

    def check(self, config: dict, secrets: dict, mode: str, request: CheckRequest) -> CheckResult:
        raise VendorError("This vendor cannot run checks")


class SandboxAdapter(VendorAdapter):
    key, label, modes = "sandbox", "Test sandbox (checks nothing)", ("test",)
    fields = ({"key": "outcome", "label": "Status every check returns", "secret": False, "required": True, "choices": list(OUTCOMES)},)

    def available(self) -> bool:
        return settings.PROVIDER_VERIFICATION_SANDBOX_ENABLED

    def test(self, config: dict, secrets: dict, mode: str) -> str:
        return "The sandbox is ready. It contacts nobody"

    def check(self, config: dict, secrets: dict, mode: str, request: CheckRequest) -> CheckResult:
        status = config.get("outcome") or "unable_to_verify"
        if status == "error":
            raise VendorError("Sandbox: the simulated vendor failed")
        return CheckResult(status, f"SANDBOX-{uuid4().hex[:8].upper()}", "Test result from the sandbox. Nothing was checked with any registry.")


ADAPTERS: dict[str, VendorAdapter] = {a.key: a for a in (SandboxAdapter(),)}
