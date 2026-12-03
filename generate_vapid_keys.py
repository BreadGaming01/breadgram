"""Generate the VAPID key pair Breadgram uses for Web Push.

Usage:
    python generate_vapid_keys.py            # create keys if missing
    python generate_vapid_keys.py --force    # rotate keys (all subscriptions
                                             # become invalid and browsers must
                                             # subscribe again)
    python generate_vapid_keys.py --show     # print the public key only

The private key is written to data/vapid_private.pem (mode 0600) and must never
be committed, copied into static/ or shared. The public key is written to
data/vapid_public.txt and is served to browsers by GET /vapid-public-key.
"""

from __future__ import annotations

import argparse
import os
import sys

import push_service


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate Breadgram VAPID keys")
    parser.add_argument("--force", action="store_true", help="rotate existing keys")
    parser.add_argument("--show", action="store_true", help="print the public key and exit")
    args = parser.parse_args()

    if args.show:
        key = push_service.get_public_key()
        if not key:
            print("No public key found. Run: python generate_vapid_keys.py", file=sys.stderr)
            return 1
        print(key)
        return 0

    result = push_service.generate_keys(force=args.force)
    if result["created"]:
        print(f"Created new VAPID keys\n  private: {push_service.PRIVATE_KEY_PATH}\n  public:  {push_service.PUBLIC_KEY_PATH}")
    else:
        print(f"Reusing existing VAPID keys\n  private: {push_service.PRIVATE_KEY_PATH}\n  public:  {push_service.PUBLIC_KEY_PATH}")
    print(f"\nPublic key:\n{result['public_key']}")
    print(f"\nVAPID subject: {push_service.VAPID_SUBJECT}")
    if push_service.VAPID_SUBJECT.endswith("@breadgram.local"):
        print("Set VAPID_SUBJECT=mailto:you@example.com before sending real notifications.")
    if os.environ.get("VAPID_PRIVATE_KEY"):
        print("\nNote: VAPID_PRIVATE_KEY is set in the environment and takes precedence over the file.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
