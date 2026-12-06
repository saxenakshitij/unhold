"""Starting states for e-mail change examples: a one-time code already sent (and verified) for the
new e-mail a spec example uses. The challenge id is recorded as ``world.ids["otp_challenge_id"]``,
so an example writes ``otp_challenge_id: "{otp_challenge_id}"``."""
from __future__ import annotations

from cms.services.otp import OtpService

#: The new e-mail the EMAIL_ADDRESS_CHANGE / CONTACT_UPDATE examples change to.
EXAMPLE_NEW_EMAIL = "new.address@example.com"


def _email_otp_sent(session, world) -> None:
    """A code was sent to the registered mobile for the example's new e-mail; not yet entered."""
    sent = OtpService(session).issue_email_change(world.account_id, EXAMPLE_NEW_EMAIL, actor="eval")
    session.flush()
    world.ids["otp_challenge_id"] = sent["challenge_id"]
    world.ids["otp_code"] = sent["dev_code"]       # in memory only; never written to a case or trace


def _email_otp_verified(session, world) -> None:
    """The caller read the code back correctly: the challenge is verified and waiting to be used."""
    _email_otp_sent(session, world)
    done = OtpService(session).verify_email_change(
        world.account_id, world.ids["otp_challenge_id"], world.ids.pop("otp_code"), EXAMPLE_NEW_EMAIL)
    assert done["verified"]
    session.flush()


SETUPS = {"email_otp_sent": _email_otp_sent, "email_otp_verified": _email_otp_verified}
