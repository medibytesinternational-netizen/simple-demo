"""Passkeys (WebAuthn) as a second sign-in factor after the password (Phase 3 D), never instead of it.

* Library: ``webauthn`` (py_webauthn, Duo Security, BSD-3-Clause), pinned in requirements.txt. It checks the
  challenge, origin, RP ID hash, user presence and signature; this module adds the rest.
* RP ID and origins come only from configuration (WEBAUTHN_RP_ID, WEBAUTHN_ORIGINS), never from a request's Host or
  Origin header. config_problems() refuses start-up with a missing or unsafe value while PASSKEYS_ENABLED is on.
  A passkey works only for the RP ID it was registered under: changing the domain later makes every passkey useless
  (staff then use their authenticator app or a backup code, and register again).
* Challenges: 32 random bytes in passkey_challenges, bound to one person and one purpose, five minutes, single use:
  taken with one conditional UPDATE before anything is verified, so a replay or a second request gets nothing.
* Signature counter: a counter of 0 is normal for many passkeys and accepted. When either side is above 0 the new
  value must be higher. The check runs only after the signature is verified (the library would check it first), so a
  forged response cannot get a passkey blocked. A counter that went backwards refuses the sign-in, blocks the passkey
  (status "review"), writes a security event and an audit entry; an Admin resolves it with an authenticator reset.
* Shared ward computers: registration asks for a security key or a phone (authenticatorAttachment cross-platform).
  A passkey stored in the computer itself is accepted only for someone with a recorded exception
  (``python -m app.passkey_exception``: IT/security lead and department head, both named, audited). The attachment is
  reported by the browser and attestation is "none", so this is a policy control the server checks, not a guarantee
  about the hardware.
* No private key is ever seen; the public key, counter and credential id are stored. Rows are never deleted (the
  production login has no DELETE): a removed passkey is marked removed and can never sign in again.
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import secrets
from datetime import timedelta
from urllib.parse import urlsplit

from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from webauthn import (
    generate_authentication_options,
    generate_registration_options,
    options_to_json,
    verify_authentication_response,
    verify_registration_response,
)
from webauthn.helpers import base64url_to_bytes, parse_authentication_credential_json, parse_registration_credential_json
from webauthn.helpers.exceptions import InvalidAuthenticationResponse, InvalidRegistrationResponse
from webauthn.helpers.structs import (
    AuthenticatorAttachment,
    AuthenticatorSelectionCriteria,
    AuthenticatorTransport,
    PublicKeyCredentialDescriptor,
    PublicKeyCredentialHint,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

from ..config import settings
from ..models import PasskeyChallenge, PasskeyCredential, PasskeyException
from . import identity
from .timeline import add_audit

CHALLENGE_SECONDS = 5 * 60
CHALLENGE_BYTES = 32
MAX_PASSKEYS = 10  # per person: enough for a key, a spare and a phone, small enough to list
MAX_NAME_LENGTH = 64
REGISTER, SIGN_IN = "register", "sign_in"
ACTIVE, REVIEW, REMOVED = "active", "review", "removed"
PLATFORM, CROSS_PLATFORM = "platform", "cross-platform"

# Hosting names under which anyone can get a subdomain (public suffixes). Such a name itself is never an RP ID: a
# passkey for it would be usable by every site on the platform. A site's own full name under one is allowed only as
# exactly that host. shortcut: a fixed list, not the full Public Suffix List; replace with it if more hosts appear.
SHARED_HOST_SUFFIXES = (
    "up.railway.app", "railway.app", "netlify.app", "vercel.app", "herokuapp.com", "onrender.com", "fly.dev",
    "github.io", "pages.dev", "workers.dev", "azurewebsites.net", "cloudfront.net", "appspot.com", "web.app",
    "firebaseapp.com", "amplifyapp.com",
)


class PasskeyError(Exception):
    """A request that cannot be completed. The message is safe to show the person."""


class PolicyRefused(PasskeyError):
    """A passkey stored in the computer itself, for someone without a recorded exception."""


# ---------- configuration ----------

def origins(config=None) -> list[str]:
    config = config or settings
    return [o.strip().rstrip("/").lower() for o in config.webauthn_origins.split(",") if o.strip()]


def config_problems(config) -> list[str]:
    """Why passkeys must not run with this configuration (empty when they are off or the values are sound)."""
    if not config.passkeys_enabled:
        return []
    rp_id = config.webauthn_rp_id.strip().lower()
    allowed = origins(config)
    problems = []
    if not rp_id or not allowed:
        return ["PASSKEYS_ENABLED needs WEBAUTHN_RP_ID and WEBAUTHN_ORIGINS (the approved hostname and its https:// "
                "origin); they are never taken from a request"]
    try:
        ipaddress.ip_address(rp_id)
        problems.append("WEBAUTHN_RP_ID must be a host name, not an IP address")
    except ValueError:
        pass
    if any(ch in rp_id for ch in ":/@ ") or rp_id.startswith(".") or rp_id.endswith("."):
        problems.append("WEBAUTHN_RP_ID must be a bare host name (no scheme, port or path)")
    if rp_id != "localhost" and "." not in rp_id:
        problems.append("WEBAUTHN_RP_ID must be a full host name")
    if rp_id in SHARED_HOST_SUFFIXES:
        problems.append(f"WEBAUTHN_RP_ID {rp_id!r} is a shared hosting suffix; use the site's own full host name")
    platform_host = any(rp_id.endswith("." + suffix) for suffix in SHARED_HOST_SUFFIXES)
    if config.medibytes_env == "production" and rp_id == "localhost":
        problems.append("WEBAUTHN_RP_ID cannot be localhost in production")
    for origin in allowed:
        parts = urlsplit(origin)
        host = parts.hostname or ""
        if parts.scheme not in ("https", "http") or not host or parts.path or parts.query or parts.fragment or parts.username:
            problems.append(f"WEBAUTHN_ORIGINS entry {origin!r} must be scheme://host[:port] only")
            continue
        if config.medibytes_env == "production" and parts.scheme != "https":
            problems.append(f"WEBAUTHN_ORIGINS entry {origin!r} must use https in production")
        if parts.scheme == "http" and host != "localhost":
            problems.append(f"WEBAUTHN_ORIGINS entry {origin!r}: plain http is allowed for localhost only")
        if platform_host and host != rp_id:
            problems.append(f"WEBAUTHN_ORIGINS entry {origin!r} must be exactly https://{rp_id} (a hosting-platform name)")
        elif host != rp_id and not host.endswith("." + rp_id):
            problems.append(f"WEBAUTHN_ORIGINS entry {origin!r} is not {rp_id} or one of its subdomains")
    return problems


def available() -> bool:
    """Passkeys can be registered and used: switched on, with a sound configuration, and two-step sign-in not off."""
    return settings.passkeys_enabled and settings.mfa_mode != "off" and not config_problems(settings)


def _rp_id() -> str:
    return settings.webauthn_rp_id.strip().lower()


# ---------- state ----------

def _now():
    from .auth import _now as wall_now  # hospital wall time, as every stored time is kept

    return wall_now()


def _hospital(model) -> list:
    return [model.tenant_id == settings.tenant_id] if hasattr(model, "tenant_id") else []


def _name(user_id: str) -> str:
    person = identity.DIRECTORY.get(user_id)
    return person.name if person else user_id


def registered(db: Session, user_id: str) -> list[PasskeyCredential]:
    """The person's passkeys that are not removed (active, or blocked for review), oldest first."""
    return (db.query(PasskeyCredential)
            .filter(PasskeyCredential.user_id == user_id, PasskeyCredential.status != REMOVED, *_hospital(PasskeyCredential))
            .order_by(PasskeyCredential.created_at, PasskeyCredential.id).all())


def has_registered(db: Session, user_id: str) -> bool:
    """Counts as a second factor (sign-in asks for one) while any passkey is not removed, even a blocked one."""
    return bool(registered(db, user_id))


def usable(db: Session, user_id: str) -> list[PasskeyCredential]:
    return [row for row in registered(db, user_id) if row.status == ACTIVE]


def platform_allowed(db: Session, user_id: str) -> bool:
    row = db.get(PasskeyException, user_id)
    return bool(row is not None and row.allowed)


def describe(row: PasskeyCredential) -> dict:
    """What the person sees: never the credential id or the public key."""
    return {"id": row.id, "name": row.name, "created_at": row.created_at, "last_used_at": row.last_used_at,
            "kind": "this_computer" if row.attachment == PLATFORM else "security_key_or_phone",
            "needs_review": row.status == REVIEW}


def _user_handle(user_id: str) -> bytes:
    """The WebAuthn user handle: a keyed hash, so the authenticator never holds the staff id or a name in it."""
    from .auth import SIGNING_KEY

    return hmac.new(SIGNING_KEY.encode(), f"passkey-user\n{settings.tenant_id}\n{user_id}".encode(), hashlib.sha256).digest()[:16]


def _descriptors(rows: list[PasskeyCredential]) -> list[PublicKeyCredentialDescriptor]:
    result = []
    for row in rows:
        transports = []
        for name in (row.transports or "").split(","):
            try:
                transports.append(AuthenticatorTransport(name))
            except ValueError:
                pass
        result.append(PublicKeyCredentialDescriptor(id=row.credential_id, transports=transports or None))
    return result


# challenges per person in one challenge lifetime, used or not: bounds the rows a loop of option requests adds, and is
# far above what cancelling and retrying a prompt needs, so a real sign-in is never refused
MAX_RECENT_CHALLENGES = 20


def _new_challenge(db: Session, user_id: str, purpose: str) -> tuple[str, bytes]:
    challenge_id, challenge, now = secrets.token_hex(16), secrets.token_bytes(CHALLENGE_BYTES), _now()
    recent = db.scalar(select(func.count()).select_from(PasskeyChallenge).where(
        PasskeyChallenge.user_id == user_id, PasskeyChallenge.created_at > now - timedelta(seconds=CHALLENGE_SECONDS),
        *_hospital(PasskeyChallenge)))
    if recent >= MAX_RECENT_CHALLENGES:
        raise PasskeyError("Too many passkey requests. Wait a few minutes and try again")
    db.add(PasskeyChallenge(id=challenge_id, user_id=user_id, purpose=purpose, challenge=challenge, created_at=now,
                            expires_at=now + timedelta(seconds=CHALLENGE_SECONDS)))
    db.commit()
    return challenge_id, challenge


def delete_stale(db: Session) -> int:
    """Delete challenges that expired more than a day ago. Needs DELETE, so only `python -m app.purge_ended_sessions`
    (owner login) calls it; the caller commits."""
    return db.execute(delete(PasskeyChallenge).where(
        PasskeyChallenge.expires_at < _now() - timedelta(days=1), *_hospital(PasskeyChallenge))).rowcount


def _take_challenge(db: Session, challenge_id: object, user_id: str, purpose: str) -> bytes | None:
    """The challenge, if it is this person's, for this purpose, unexpired and unused; it is used up here, before any
    verification, so it can never be tried twice (one conditional UPDATE: two requests at once get it once)."""
    if not isinstance(challenge_id, str) or len(challenge_id) != 32:
        return None
    now = _now()
    taken = db.execute(
        update(PasskeyChallenge)
        .where(PasskeyChallenge.id == challenge_id, PasskeyChallenge.user_id == user_id,
               PasskeyChallenge.purpose == purpose, PasskeyChallenge.used_at.is_(None),
               PasskeyChallenge.expires_at > now, *_hospital(PasskeyChallenge))
        .values(used_at=now)
    ).rowcount
    db.commit()
    if taken != 1:
        return None
    row = db.get(PasskeyChallenge, challenge_id)
    return row.challenge if row is not None else None


# ---------- registration ----------

def registration_options(db: Session, user: identity.User) -> tuple[str, dict]:
    """Start registering: (challenge id for the session, options for navigator.credentials.create)."""
    rows = registered(db, user.id)
    if len(rows) >= MAX_PASSKEYS:
        raise PasskeyError(f"You already have {MAX_PASSKEYS} passkeys. Remove one first")
    challenge_id, challenge = _new_challenge(db, user.id, REGISTER)
    platform = platform_allowed(db, user.id)
    options = generate_registration_options(
        rp_id=_rp_id(), rp_name=settings.webauthn_rp_name, user_id=_user_handle(user.id), user_name=user.id,
        user_display_name=user.name, challenge=challenge, timeout=CHALLENGE_SECONDS * 1000,
        authenticator_selection=AuthenticatorSelectionCriteria(
            # A security key or phone unless this person has a recorded exception for their own computer.
            authenticator_attachment=None if platform else AuthenticatorAttachment.CROSS_PLATFORM,
            resident_key=ResidentKeyRequirement.DISCOURAGED,  # a second factor: the password already says who
            user_verification=UserVerificationRequirement.PREFERRED,
        ),
        exclude_credentials=_descriptors(rows),
        hints=None if platform else [PublicKeyCredentialHint.SECURITY_KEY, PublicKeyCredentialHint.HYBRID],
    )
    return challenge_id, json.loads(options_to_json(options))


def register(db: Session, user: identity.User, challenge_id: object, credential: dict, name: str) -> list[str] | None:
    """Verify and store a new passkey. Returns new backup codes when this is the person's first second factor (they
    are the way back in if the passkey is lost), else None. Audited; commits. PasskeyError / PolicyRefused."""
    from . import mfa

    challenge = _take_challenge(db, challenge_id, user.id, REGISTER)
    if challenge is None:
        raise PasskeyError("That request ran out or was already used. Start adding the passkey again")
    try:
        parsed = parse_registration_credential_json(credential)
        verified = verify_registration_response(credential=parsed, expected_challenge=challenge,
                                                expected_rp_id=_rp_id(), expected_origin=origins())
    except (InvalidRegistrationResponse, ValueError, TypeError, KeyError) as exc:
        raise PasskeyError("The passkey could not be verified. Try again") from exc
    attachment = parsed.authenticator_attachment.value if parsed.authenticator_attachment else None
    transports = [t.value for t in (parsed.response.transports or [])]
    if attachment != CROSS_PLATFORM and not platform_allowed(db, user.id):
        # Unknown counts as the computer itself: fail closed. Reported by the browser, so a policy check, not proof.
        from . import security_events

        security_events.record_account_event(security_events.PASSKEY_POLICY_REFUSED, account=user.id, status=403)
        raise PolicyRefused("Use a security key or your phone. A passkey saved on this computer is allowed only on a "
                            "computer assigned to you, with an exception approved by IT and your department head")
    if db.query(PasskeyCredential).filter(PasskeyCredential.credential_id == verified.credential_id,
                                          *_hospital(PasskeyCredential)).first() is not None:
        raise PasskeyError("This passkey is already registered")
    first_factor = not mfa.has_second_factor(db, user.id)
    now = _now()
    db.add(PasskeyCredential(
        id=secrets.token_hex(16), user_id=user.id, credential_id=verified.credential_id,
        public_key=verified.credential_public_key, sign_count=verified.sign_count, transports=",".join(transports),
        attachment=attachment or PLATFORM, aaguid=str(verified.aaguid or "")[:36],
        name=(name.strip() or "Passkey")[:MAX_NAME_LENGTH], status=ACTIVE, created_at=now))
    codes = mfa._new_backup_codes(db, user.id) if first_factor else None
    add_audit(db, "passkey_registered", "user", user.id, actor_name=_name(user.id), actor_id=user.id,
              meta={"kind": attachment or "unknown", "backup_codes": "issued" if codes else "unchanged"})
    try:
        db.commit()
    except IntegrityError:  # the same passkey registered by another request at the same moment
        db.rollback()
        raise PasskeyError("This passkey is already registered") from None
    return codes


# ---------- sign-in (the second step) ----------

def sign_in_options(db: Session, user: identity.User) -> tuple[str, dict]:
    """(challenge id for the session, options for navigator.credentials.get) limited to the person's usable passkeys."""
    rows = usable(db, user.id)
    if not rows:
        raise PasskeyError("No passkey can be used for this account. Use your authenticator app or a backup code")
    challenge_id, challenge = _new_challenge(db, user.id, SIGN_IN)
    options = generate_authentication_options(rp_id=_rp_id(), challenge=challenge, timeout=CHALLENGE_SECONDS * 1000,
                                              allow_credentials=_descriptors(rows),
                                              user_verification=UserVerificationRequirement.PREFERRED)
    return challenge_id, json.loads(options_to_json(options))


def authenticate(db: Session, user_id: str, challenge_id: object, credential: dict) -> str:
    """Check a passkey response for the person whose password was right: "ok", "invalid" or "rollback". Commits."""
    challenge = _take_challenge(db, challenge_id, user_id, SIGN_IN)
    if challenge is None:
        return "invalid"
    try:
        parsed = parse_authentication_credential_json(credential)
    except (InvalidAuthenticationResponse, ValueError, TypeError, KeyError):
        return "invalid"
    row = (db.query(PasskeyCredential)
           .filter(PasskeyCredential.credential_id == parsed.raw_id, PasskeyCredential.user_id == user_id,
                   PasskeyCredential.status == ACTIVE, *_hospital(PasskeyCredential)).first())
    if row is None:
        return "invalid"  # someone else's passkey, a removed or blocked one, or none at all
    stored = int(row.sign_count or 0)
    try:
        # Counter 0 here: the library would compare counters before checking the signature; done below instead.
        verified = verify_authentication_response(credential=parsed, expected_challenge=challenge,
                                                  expected_rp_id=_rp_id(), expected_origin=origins(),
                                                  credential_public_key=row.public_key, credential_current_sign_count=0)
    except (InvalidAuthenticationResponse, ValueError, TypeError, KeyError):
        return "invalid"
    new = int(verified.new_sign_count)
    if (new > 0 or stored > 0) and new <= stored:
        _block_for_review(db, row, stored, new)
        return "rollback"
    used = db.execute(
        update(PasskeyCredential)
        .where(PasskeyCredential.id == row.id, PasskeyCredential.status == ACTIVE, PasskeyCredential.sign_count == stored,
               *_hospital(PasskeyCredential))
        .values(sign_count=new, last_used_at=_now())
    ).rowcount
    db.commit()
    return "ok" if used == 1 else "invalid"


def _block_for_review(db: Session, row: PasskeyCredential, stored: int, new: int) -> None:
    """A signed response whose counter did not move forward: the passkey may have been copied. Block it."""
    from . import security_events

    db.execute(update(PasskeyCredential).where(PasskeyCredential.id == row.id, PasskeyCredential.status == ACTIVE,
                                               *_hospital(PasskeyCredential))
               .values(status=REVIEW, flagged_at=_now()))
    add_audit(db, "passkey_blocked_for_review", "user", row.user_id, actor_type="system",
              actor_name="Passkey counter check", meta={"reason": "signature_counter_went_backwards",
                                                        "stored_counter": stored, "received_counter": new})
    db.commit()
    security_events.record_account_event(security_events.PASSKEY_COUNTER_ROLLBACK, account=row.user_id, status=401)


# ---------- removal ----------

def remove_own(db: Session, session: dict, user_id: str, passkey_id: str) -> bool:
    """The person removes one of their passkeys: every other session of theirs ends (as for a password change), this
    one stays. False when there is no such passkey of theirs. Audited; commits."""
    from .auth import revoke_user_sessions

    removed = db.execute(
        update(PasskeyCredential)
        .where(PasskeyCredential.id == passkey_id, PasskeyCredential.user_id == user_id,
               PasskeyCredential.status != REMOVED, *_hospital(PasskeyCredential))
        .values(status=REMOVED, removed_at=_now(), removed_reason="user")
    ).rowcount
    if removed != 1:
        db.rollback()
        return False
    ended = revoke_user_sessions(db, user_id, "passkey_removed", keep=session)
    add_audit(db, "passkey_removed", "user", user_id, actor_name=_name(user_id), actor_id=user_id,
              meta={"how": "self_service", "other_sessions": ended})
    db.commit()
    return True


def remove_all(db: Session, user_id: str, reason: str, *, only_platform: bool = False) -> int:
    """Mark the person's passkeys removed (reason mfa_reset or policy). The caller ends sessions, audits, commits."""
    extra = [PasskeyCredential.attachment == PLATFORM] if only_platform else []
    return db.execute(
        update(PasskeyCredential)
        .where(PasskeyCredential.user_id == user_id, PasskeyCredential.status != REMOVED, *extra,
               *_hospital(PasskeyCredential))
        .values(status=REMOVED, removed_at=_now(), removed_reason=reason)
    ).rowcount


# ---------- shared-computer exceptions (operator command) ----------

def set_platform_exception(db: Session, user_id: str, *, allowed: bool, it_approver: str = "",
                           department_approver: str = "", reason: str = "") -> int:
    """Record (allowed) or withdraw an exception for passkeys stored in the person's own computer. Withdrawing removes
    those passkeys and, if any were removed, ends every session of the person. Audited; commits. Passkeys removed."""
    from .auth import ensure_staff_row, revoke_user_sessions

    it_approver, department_approver, reason = it_approver.strip(), department_approver.strip(), reason.strip()
    if allowed and (not it_approver or not department_approver or not reason):
        raise PasskeyError("An exception needs the IT/security lead, the department head and a reason")
    if allowed and it_approver.casefold() == department_approver.casefold():
        raise PasskeyError("The IT/security lead and the department head must be two different people")
    person = identity.DIRECTORY.get(user_id)
    if person is None:
        raise PasskeyError(f"No active staff member {user_id}")
    ensure_staff_row(db, person)  # the exception row refers to the users row
    row = db.get(PasskeyException, user_id)
    if row is None:
        row = PasskeyException(user_id=user_id)
        db.add(row)
    row.allowed, row.recorded_at = allowed, _now()
    row.it_approver = it_approver[:128] if allowed else row.it_approver
    row.department_approver = department_approver[:128] if allowed else row.department_approver
    row.reason = reason[:500] if allowed else (reason[:500] or row.reason)
    removed = 0 if allowed else remove_all(db, user_id, "policy", only_platform=True)
    ended = revoke_user_sessions(db, user_id, "passkey_removed") if removed else 0
    meta = ({"it_approver": it_approver, "department_approver": department_approver, "reason": reason} if allowed
            else {"passkeys_removed": removed, "sessions_ended": ended})
    add_audit(db, "passkey_exception_granted" if allowed else "passkey_exception_withdrawn", "user", user_id,
              actor_type="system", actor_name="Operator command line", meta=meta)
    db.commit()
    return removed
