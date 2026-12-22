# Signed public updates (schema 1)

RiftDesk's in-app updater verifies a separate publisher-controlled RSA-3072
PKCS#1 v1.5 SHA-256 signature with Windows CNG. It never uses GitHub CLI,
access tokens, authentication fallback, or executable replacement. GitHub's
asset hashes are an independent consistency check, not the signing authority.
An unsigned/nonmatching release remains manual-only. The published application
and local machine must be trusted; signature verification is not a sandbox.

Required release attachments for a newer stable tag vMAJOR.MINOR.PATCH:

- RiftDesk-Setup.exe: public first-party launcher, 1 KiB–64 MiB.
- RiftDesk-update.json: canonical JSON UTF-8 bytes, no trailing newline.
- RiftDesk-update.sig: raw RSA signature, exactly 384 bytes (not base64).

Manifest fields (lowercase SHA-256 hex, integer size, canonical version):

    {"asset":"RiftDesk-Setup.exe","channel":"stable","key_id":"...","repository":"bruhdreamyxr-alt/riftdesk","schema":1,"sha256":"...","size":12345,"version":"1.0.3"}

Serialize with json.dumps(obj, sort_keys=True, separators=(",",":"),
ensure_ascii=True).encode("utf-8"). Sign those exact bytes. All three GitHub
assets must provide uploaded state, unique asset IDs, sizes and SHA-256 digests.

The public anchor release-signing-public.json contains algorithm
"RSA-PKCS1-SHA256", modulus (768 lowercase hex digits, big-endian),
exponent (integer 65537), and key_id (SHA-256 of the modulus bytes followed
by the big-endian exponent bytes 01 00 01). The public updater does not
contain, export, discover, or access a private key. A matching public anchor
is embedded in the new signed setup; key rotation requires a separate explicit
trusted migration procedure.

## Desktop integration

- check_signed_update(current=None) returns SignedUpdate or None if the
  published stable version isn't newer. ValueError means unavailable/invalid
  signed update; the caller can offer the official release page manually.
- download_verified_update(update, progress=callback, cancelled=predicate)
  returns a verified staged Path. Call only after explicit user consent,
  on a worker thread. Progress callback receives completed and total bytes.
  Cancellation raises InterruptedError; verification errors raise ValueError.
- verify_staged_update(update, path) performs signature, version, setup SHA-256,
  public marker, anchor and local path/tree checks again. Do this immediately
  before user-approved launch. The backend does not launch Setup. The UI
  must not automatically close an active job or start any unverified file.
  The verified public Setup UI retains its own consent and cancellation.
  A cancelled download leaves the current app untouched.

Do not publish until the final Setup hash is known and the detached signature
has been checked against the embedded public anchor. Keep publisher signing
material out of the repository and all release assets.

## Offline tests

Use the candidate Python environment with the candidate root on sys.path.
Run tests/test_signed_updates.py. The real Windows CNG test creates a fresh
ephemeral QA key, verifies a signature and rejects tampering; it never uses
the production signing key. Fake downloads cover forged metadata, malformed or
unsigned releases, replay/downgrade, cancellation, corruption, and local
stage changes. No real release download or installation occurs.
