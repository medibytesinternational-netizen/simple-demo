"""Two-step sign-in with an authenticator app (RFC 6238 TOTP) and single-use backup codes.

* Codes: HMAC-SHA1, 6 digits, 30-second steps, the form every authenticator app supports. The current step and
  the one before it are accepted (a code typed just as it rolls over still works), never a future step. The last
  step accepted is stored and only a later one is accepted after it, in one conditional UPDATE, so a code cannot
  be used twice, even by two requests at once.
* Seed: 20 random bytes, stored as AES-256-GCM ciphertext under MFA_ENCRYPTION_KEY (the file_crypto key format,
  with rotation through MFA_ENCRYPTION_PREVIOUS_KEYS). The associated data names the hospital and the person, so a
  seed copied onto another account does not decrypt.
* Backup codes: 10 per person, 80 random bits each, shown once, stored as SHA-256; each works once. A new set or a
  reset retires the old set.
* Rollout (config.mfa_mode): off, log or enforce, with MFA_REQUIRED_ROLES (see sign_in_step).
* Recovery: a backup code at sign-in; or an operator-assisted reset (an Admin in the app, or
  ``python -m app.reset_mfa`` for an Admin who is locked out), audited, which ends every session of the person.
* Passkeys (services/passkeys.py, Phase 3 D) are the other second factor: anyone with a TOTP app or a passkey is
  asked for one at sign-in (has_second_factor), backup codes work with either, and a reset removes both.

No SMS or e-mail codes are offered: they are weaker than the factor they would stand in for.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import os
import secrets
import struct
import time
from urllib.parse import quote

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy import or_, update
from sqlalchemy.orm import Session

from ..config import effective_mfa_mode, hospital_today, settings
from ..models import MfaBackupCode, MfaFactor
from . import file_crypto, identity
from .timeline import add_audit

STEP_SECONDS = 30
DIGITS = 6
ACCEPTED_STEPS = (0, -1)  # the current step and the one before it (approved roadmap: steps [-1, 0])
CURRENT_STEP_ONLY = (0,)  # TOTP_ACCEPT_PREVIOUS_STEP=0: a code lives at most 30 seconds (ASVS 6.5.5)
SEED_BYTES = 20
BACKUP_CODES = 10
BACKUP_CODE_BYTES = 15  # 120 bits: 24 base32 characters. ASVS 6.5.2 allows an unsalted fast hash from 112 bits.
# Codes issued before the change (10 bytes, 80 bits) keep working until used or replaced, unless
# LEGACY_BACKUP_CODES_ACCEPTED=0 (forced replacement, the lead's decision).
LEGACY_BACKUP_CODE_LENGTH = 10 * 8 // 5
ISSUER = "MediBytes"

_epoch = time.time  # replaced in tests


class MfaError(RuntimeError):
    """The authenticator seed could not be stored or read. The message never carries a key or a seed."""


class AlreadyEnrolled(MfaError):
    """A new authenticator would replace a confirmed one without a current code having been checked first."""


# ---------- RFC 6238 ----------

def totp(seed: bytes, step: int) -> str:
    """The code for one 30-second step (RFC 4226 dynamic truncation)."""
    # HMAC-SHA-1 is what RFC 6238 and authenticator apps use; SHA-1's collision weakness does not affect HMAC.
    digest = hmac.new(seed, struct.pack(">Q", step), hashlib.sha1).digest()  # NOSONAR
    offset = digest[-1] & 0x0F
    number = struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF
    return str(number % 10 ** DIGITS).zfill(DIGITS)


def current_step() -> int:
    return int(_epoch() // STEP_SECONDS)


def _matching_step(seed: bytes, code: str, after: int | None) -> int | None:
    """The accepted step this code belongs to, later than ``after``; None if it matches none."""
    if len(code) != DIGITS or not code.isdigit():
        return None
    now = current_step()
    for offset in ACCEPTED_STEPS if settings.totp_accept_previous_step else CURRENT_STEP_ONLY:
        step = now + offset
        if (after is None or step > after) and hmac.compare_digest(totp(seed, step), code):
            return step
    return None


def new_seed() -> bytes:
    return secrets.token_bytes(SEED_BYTES)


def seed_text(seed: bytes) -> str:
    """The seed as base32 without padding: what a person types into an authenticator app."""
    return base64.b32encode(seed).decode().rstrip("=")


def seed_from_text(text: str) -> bytes:
    return base64.b32decode(text + "=" * (-len(text) % 8))


def provisioning_uri(seed: bytes, account: str) -> str:
    """otpauth:// link an authenticator app understands (on a phone, opening it adds the account)."""
    label = quote(f"{ISSUER}:{account}")
    return f"otpauth://totp/{label}?secret={seed_text(seed)}&issuer={quote(ISSUER)}&algorithm=SHA1&digits={DIGITS}&period={STEP_SECONDS}"


# ---------- seed encryption ----------

def _aad(user_id: str) -> bytes:
    return f"{settings.tenant_id}\nmfa-seed\n{user_id}".encode()


def _keys() -> tuple[str, dict[str, bytes]]:
    try:
        return file_crypto.load_key_set(settings.mfa_encryption_key, settings.mfa_encryption_key_id,
                                         settings.mfa_encryption_previous_keys, "MFA_ENCRYPTION_KEY")
    except file_crypto.StorageError as exc:
        raise MfaError(str(exc)) from None


def _encrypt(user_id: str, seed: bytes) -> tuple[bytes, str]:
    key_id, keys = _keys()
    nonce = os.urandom(12)
    return nonce + AESGCM(keys[key_id]).encrypt(nonce, seed, _aad(user_id)), key_id


def _decrypt(user_id: str, key_id: str, blob: bytes) -> bytes:
    _, keys = _keys()
    key = keys.get(key_id)
    if key is None:
        raise MfaError("The authenticator seed was encrypted with a key that is not configured")
    try:
        return AESGCM(key).decrypt(blob[:12], blob[12:], _aad(user_id))
    except InvalidTag:
        raise MfaError("The authenticator seed failed its authentication check") from None


# ---------- state ----------

def _now():
    from .auth import _now as wall_now  # hospital wall time, as every stored time is kept

    return wall_now()


def _hospital(model) -> list:
    return [model.tenant_id == settings.tenant_id] if hasattr(model, "tenant_id") else []


def _factor(db: Session, user_id: str) -> MfaFactor | None:
    return db.get(MfaFactor, user_id)


def is_enrolled(db: Session, user_id: str) -> bool:
    factor = _factor(db, user_id)
    return factor is not None and factor.confirmed_at is not None and factor.secret_enc is not None


def has_second_factor(db: Session, user_id: str) -> bool:
    """An authenticator app or a passkey (not removed): sign-in asks for one, and replacing or adding one needs it."""
    from . import passkeys

    return is_enrolled(db, user_id) or passkeys.has_registered(db, user_id)


def mode() -> str:
    """The MFA mode in force now: MFA_MODE, except that production log mode becomes enforce after its deadline
    (config.effective_mfa_mode, with the deadline the database fixed), without a restart (D-AZ-05)."""
    from . import security_rollout

    return effective_mfa_mode(settings, hospital_today(), security_rollout.deadline())


def required_for(user: identity.User) -> bool:
    return mode() != "off" and user.role in settings.mfa_required_roles


def sign_in_step(db: Session, user: identity.User) -> str | None:
    """What sign-in still needs after the right password: "verify" (a code), "setup" (enrol now), or None.

    off: nothing, for anyone. log and enforce: anyone who set up an authenticator is asked for a code. enforce also
    makes staff in MFA_REQUIRED_ROLES without one set it up before the session starts; log lets them in (the caller
    writes a security event)."""
    current = mode()
    if current == "off":
        return None
    if has_second_factor(db, user.id):
        return "verify"
    if current == "enforce" and required_for(user):
        return "setup"
    return None


def unused_backup_codes(db: Session, user_id: str) -> int:
    return db.query(MfaBackupCode).filter(MfaBackupCode.user_id == user_id, MfaBackupCode.used_at.is_(None),
                                          *_hospital(MfaBackupCode)).count()


def status(db: Session, user: identity.User) -> dict:
    from . import passkeys

    return {"mode": mode(), "enrolled": is_enrolled(db, user.id), "required": required_for(user),
            "backup_codes_left": unused_backup_codes(db, user.id),
            "has_second_factor": has_second_factor(db, user.id), "passkeys_available": passkeys.available(),
            "passkey_on_this_computer_allowed": passkeys.platform_allowed(db, user.id)}


# ---------- codes ----------

def _backup_hash(code: str) -> bytes:
    return hashlib.sha256(_normalise_backup(code).encode()).digest()


def _normalise_backup(code: str) -> str:
    return "".join(ch for ch in code.upper() if ch.isalnum())


def _new_backup_codes(db: Session, user_id: str) -> list[str]:
    """Retire the person's unused codes and store a new set; the codes are returned once and never stored plain."""
    now = _now()
    db.execute(update(MfaBackupCode).where(MfaBackupCode.user_id == user_id, MfaBackupCode.used_at.is_(None),
                                           *_hospital(MfaBackupCode)).values(used_at=now))
    codes = []
    for _ in range(BACKUP_CODES):
        text = base64.b32encode(secrets.token_bytes(BACKUP_CODE_BYTES)).decode()
        codes.append("-".join(text[i:i + 4] for i in range(0, len(text), 4)))
        db.add(MfaBackupCode(code_hash=_backup_hash(text), user_id=user_id, created_at=now))
    return codes


def verify(db: Session, user_id: str, code: str) -> str | None:
    """Check a sign-in code: "totp" or "backup" when it is right (and now used up), None when not. Commits.
    Backup codes work for anyone who has them, with an authenticator app or only passkeys."""
    code = code.strip().replace(" ", "")
    factor = _factor(db, user_id)
    seed = None
    if factor is not None and factor.confirmed_at is not None and factor.secret_enc is not None:
        try:
            seed = _decrypt(user_id, factor.key_id, factor.secret_enc)
        except MfaError:
            logging.getLogger("medibytes.auth").warning("An authenticator seed could not be read; only backup codes work for that person")
    if seed is not None:
        step = _matching_step(seed, code, factor.last_step)
        if step is not None:
            # Only a later step than the last one accepted: a replay, or the same code in two requests, gets 0 rows.
            accepted = db.execute(
                update(MfaFactor)
                .where(MfaFactor.user_id == user_id, or_(MfaFactor.last_step.is_(None), MfaFactor.last_step < step),
                       *_hospital(MfaFactor))
                .values(last_step=step)
            ).rowcount
            db.commit()
            return "totp" if accepted == 1 else None
    length = len(_normalise_backup(code))
    if length == BACKUP_CODE_BYTES * 8 // 5 or (length == LEGACY_BACKUP_CODE_LENGTH and settings.legacy_backup_codes_accepted):
        used = db.execute(
            update(MfaBackupCode)
            .where(MfaBackupCode.code_hash == _backup_hash(code), MfaBackupCode.user_id == user_id,
                   MfaBackupCode.used_at.is_(None), *_hospital(MfaBackupCode))
            .values(used_at=_now())
        ).rowcount
        db.commit()
        if used == 1:
            add_audit(db, "mfa_backup_code_used", "user", user_id, actor_name=_name(user_id), actor_id=user_id)
            db.commit()
            return "backup"
    return None


def confirm_setup(db: Session, user_id: str, seed: bytes, code: str, *, may_replace: bool = False) -> list[str] | None:
    """Finish setting up an authenticator: the first code proves the app holds the seed. Stores the encrypted seed,
    issues a new set of backup codes and audits it. None when the code is wrong. A confirmed authenticator is replaced
    only with may_replace (the caller checked a current code first); otherwise AlreadyEnrolled."""
    step = _matching_step(seed, code.strip().replace(" ", ""), None)
    if step is None:
        return None
    if is_enrolled(db, user_id) and not may_replace:
        raise AlreadyEnrolled("An authenticator is already set up")
    blob, key_id = _encrypt(user_id, seed)
    factor = _factor(db, user_id)
    if factor is None:
        factor = MfaFactor(user_id=user_id)
        db.add(factor)
    factor.secret_enc, factor.key_id, factor.last_step, factor.confirmed_at = blob, key_id, step, _now()
    codes = _new_backup_codes(db, user_id)
    add_audit(db, "mfa_enrolled", "user", user_id, actor_name=_name(user_id), actor_id=user_id)
    db.commit()
    return codes


def regenerate_backup_codes(db: Session, user_id: str) -> list[str]:
    if not has_second_factor(db, user_id):
        raise MfaError("Set up an authenticator app or a passkey first")
    codes = _new_backup_codes(db, user_id)
    add_audit(db, "mfa_backup_codes_replaced", "user", user_id, actor_name=_name(user_id), actor_id=user_id)
    db.commit()
    return codes


IDENTITY_CHECK_MIN, IDENTITY_CHECK_MAX = 10, 300
IDENTITY_CHECK_NEEDED = ("Say how you confirmed it is really this person (for example: in person, hospital ID badge "
                         "checked) before resetting their authenticator")


def identity_check_problem(identity_check: str | None) -> str | None:
    """Why this identity-check note is refused (ASVS 6.4.4), or None. Required in production and with
    MFA_RESET_REQUIRES_IDENTITY_CHECK."""
    text = (identity_check or "").strip()
    if not text:
        required = settings.mfa_reset_requires_identity_check or settings.medibytes_env == "production"
        return IDENTITY_CHECK_NEEDED if required else None
    if not IDENTITY_CHECK_MIN <= len(text) <= IDENTITY_CHECK_MAX:
        return f"The identity check needs {IDENTITY_CHECK_MIN} to {IDENTITY_CHECK_MAX} characters"
    return None


def reset(db: Session, user_id: str, *, actor_type: str = "user", actor_name: str | None = None,
          identity_check: str | None = None, operator: dict | None = None) -> None:
    """Operator-assisted recovery: forget the person's authenticator, passkeys and backup codes and end every session
    they have, so they set up a new app at their next sign-in (enforce) or may (log). Audited with how their identity
    was checked, when given (the caller validated it with identity_check_problem); commits."""
    from . import passkeys
    from .auth import revoke_user_sessions

    db.execute(update(MfaFactor).where(MfaFactor.user_id == user_id, *_hospital(MfaFactor))
               .values(secret_enc=None, key_id=None, last_step=None, confirmed_at=None))
    db.execute(update(MfaBackupCode).where(MfaBackupCode.user_id == user_id, MfaBackupCode.used_at.is_(None),
                                           *_hospital(MfaBackupCode)).values(used_at=_now()))
    removed = passkeys.remove_all(db, user_id, "mfa_reset")
    revoke_user_sessions(db, user_id, "mfa_reset")
    add_audit(db, "mfa_reset", "user", user_id, actor_type=actor_type, actor_name=actor_name,
              meta={"sessions": "revoked", "passkeys_removed": removed,
                    **({"identity_check": identity_check.strip()} if identity_check and identity_check.strip() else {}),
                    **(operator or {})})
    db.commit()


def _name(user_id: str) -> str:
    person = identity.DIRECTORY.get(user_id)
    return person.name if person else user_id
