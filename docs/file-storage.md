# File storage (Phase 7)

File bytes are kept in the database by default (`STORAGE_BACKEND=database`), exactly as before. With
`STORAGE_BACKEND=filesystem` (development and tests only; production refuses to start with it) or `s3` (any
S3-compatible bucket), files of `FILE_INLINE_MAX_BYTES` (64 KiB) or more are stored as AES-256-GCM encrypted objects
instead. Smaller files and the intake `meta.json` always stay in the database. The `stored_files` row remains the
index: key, MIME type, size, SHA-256, hospital, and where the bytes are (`storage`, `object_key`, `enc_key_id`).

* Objects are private. The app is the only reader; there are no public or presigned URLs. Downloads still go through
  the authenticated routes, which still decide by role and patient.
* Object keys are `<tenant id>/<128-bit random>`, made by the server. The database rejects an object key that does not
  start with the row's own tenant id, and the encryption binds each object to its hospital and key.
* Every read decrypts, then checks size and SHA-256. A failed check is an error, never a file.

## The master key (FILE_ENCRYPTION_KEY)

Base64 of 32 random bytes, in the environment only: never in the database, the repository, logs or a report. Make one with
`python -c "from app.services.file_crypto import generate_key; print(generate_key())"`.

**Back it up, separately from both the database and the bucket.** Anyone holding the database, the bucket and the
key can read every file; without the key the encrypted files cannot be read by anyone, including you. Keep at least two
copies in your secret manager or an offline, access-controlled store, and test a restore: decrypt one file from a
restored bucket using only the backed-up key.

Rotation: set a new `FILE_ENCRYPTION_KEY` with a new `FILE_ENCRYPTION_KEY_ID` and move the old one to
`FILE_ENCRYPTION_PREVIOUS_KEYS` (`k1:base64,k0:base64`). New files use the new key; old files stay readable while their
key id is listed. Never remove a key id that any `stored_files.enc_key_id` still uses. (Re-encrypting old files under a
new key is not built yet.)

## Moving existing files: `python -m app.migrate_files`

Dry run by default. `--copy` encrypts each database file into the store and reads it back, checking size and SHA-256,
and keeps the database bytes. `--switch` starts reading verified files from the store. `--revert` reads them from the
database again. Nothing here deletes or empties database bytes; that is a later, separately approved step that needs a
verified backup and a restore test first. Real runs in production need `--confirm-production`.

Reading an object row needs the store configured: do not set `STORAGE_BACKEND=database` while object rows exist (the app
refuses to serve them rather than guess); run `--revert` first, or keep the object settings.
