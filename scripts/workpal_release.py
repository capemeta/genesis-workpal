"""CLI for WorkPal build identity, release bundles and sanitized fixtures."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from jiuwenswarm.genesis_updates import release  # noqa: E402
from jiuwenswarm.genesis_updates.identity import PRODUCT, target_key_for  # noqa: E402


def _load_build_config_version() -> str:
    sys.path.insert(0, str(ROOT / "scripts"))
    import build_config  # noqa: PLC0415

    return build_config.load_build_config(ROOT).version


def _add_build_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--edition", required=True, choices=("personal", "enterprise"))
    parser.add_argument("--target-key", required=True)
    parser.add_argument("--build-no", required=True, type=int)
    parser.add_argument("--display-version", default=_load_build_config_version())
    parser.add_argument("--app-id", required=True)
    parser.add_argument("--source-ref", default="")
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--signing-key", default=os.environ.get("WORKPAL_RELEASE_SIGNING_KEY", ""))
    parser.add_argument("--key-id", default=os.environ.get("WORKPAL_RELEASE_KEY_ID", "workpal-release-v1"))
    parser.add_argument("--signer", default=os.environ.get("WORKPAL_RELEASE_SIGNER", "WorkPal Release"))
    parser.add_argument("--trust-domain", default=os.environ.get("WORKPAL_RELEASE_TRUST_DOMAIN", "workpal-production"))
    parser.add_argument("--api-base-url", default=os.environ.get("WORKPAL_UPDATE_API_BASE_URL", ""))
    parser.add_argument("--portal-url", default=os.environ.get("WORKPAL_UPDATE_PORTAL_URL", ""))
    parser.add_argument("--tuf-metadata-base-url", default=os.environ.get("WORKPAL_UPDATE_TUF_METADATA_BASE_URL", ""))
    parser.add_argument("--expected-publisher", default=os.environ.get("WORKPAL_EXPECTED_PUBLISHER", ""))
    parser.add_argument(
        "--code-signing-mode",
        default=os.environ.get("WORKPAL_CODE_SIGNING_MODE", ""),
        choices=("", "strict", "advisory"),
    )
    parser.add_argument("--apt-source-uri", default=os.environ.get("WORKPAL_APT_SOURCE_URI", ""))
    parser.add_argument("--auto-update-enabled", action="store_true")
    parser.add_argument("--allow-test-keys", action="store_true")


def _cmd_prepare(args: argparse.Namespace) -> int:
    build_input = release.build_input_from_args(args)
    result = release.prepare_release(
        Path(args.out_dir),
        build_input,
        signing_key_path=Path(args.signing_key) if args.signing_key else None,
        key_id=args.key_id,
        signer=args.signer,
        trust_domain=args.trust_domain,
        allow_test_keys=args.allow_test_keys,
    )
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


def _cmd_finalize(args: argparse.Namespace) -> int:
    manifest = release.finalize_release(
        Path(args.out_dir),
        Path(args.artifact),
        signing_key_path=Path(args.signing_key) if args.signing_key else None,
        key_id=args.key_id,
        signer=args.signer,
        allow_test_keys=args.allow_test_keys,
        publisher={"kind": args.publisher_kind, "subject": args.publisher_subject} if args.publisher_subject else None,
    )
    print(json.dumps({"manifest": manifest}, ensure_ascii=False, sort_keys=True))
    return 0


def _cmd_verify(args: argparse.Namespace) -> int:
    outcome = release.verify_release_bundle(
        Path(args.bundle),
        trust_path=Path(args.trust) if args.trust else None,
        expected_target_key=args.expected_target_key or None,
        expected_edition=args.expected_edition or None,
        allow_test=args.allow_test,
        require_phase1=not args.allow_non_phase1,
    )
    print(json.dumps(outcome.to_dict(), ensure_ascii=False, sort_keys=True))
    return 0 if outcome.ok else 1


def _cmd_fixtures(args: argparse.Namespace) -> int:
    index = release.generate_fixtures(Path(args.out))
    failures = release.run_fixture_verification(Path(args.out) / "index.json")
    print(json.dumps({"out": args.out, "cases": len(index["cases"]), "failures": failures}, ensure_ascii=False))
    return 0 if not failures else 1


def _cmd_target_key(args: argparse.Namespace) -> int:
    print(target_key_for(args.edition, args.profile_id))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    prepare_parser = sub.add_parser("prepare", help="derive and sign the install description")
    _add_build_args(prepare_parser)
    prepare_parser.set_defaults(func=_cmd_prepare)

    finalize_parser = sub.add_parser("finalize", help="write the signed outer release manifest")
    finalize_parser.add_argument("--out-dir", required=True)
    finalize_parser.add_argument("--artifact", required=True)
    finalize_parser.add_argument("--signing-key", default=os.environ.get("WORKPAL_RELEASE_SIGNING_KEY", ""))
    finalize_parser.add_argument("--key-id", default=os.environ.get("WORKPAL_RELEASE_KEY_ID", "workpal-release-v1"))
    finalize_parser.add_argument("--signer", default=os.environ.get("WORKPAL_RELEASE_SIGNER", "WorkPal Release"))
    finalize_parser.add_argument("--publisher-kind", default="")
    finalize_parser.add_argument("--publisher-subject", default="")
    finalize_parser.add_argument("--allow-test-keys", action="store_true")
    finalize_parser.set_defaults(func=_cmd_finalize)

    verify_parser = sub.add_parser("verify", help="verify a release bundle")
    verify_parser.add_argument("--bundle", required=True)
    verify_parser.add_argument("--trust", default="")
    verify_parser.add_argument("--expected-target-key", default="")
    verify_parser.add_argument("--expected-edition", default="", choices=("", "personal", "enterprise"))
    verify_parser.add_argument("--allow-test", action="store_true")
    verify_parser.add_argument("--allow-non-phase1", action="store_true")
    verify_parser.set_defaults(func=_cmd_verify)

    fixtures_parser = sub.add_parser("fixtures", help="regenerate sanitized test fixtures")
    fixtures_parser.add_argument("--out", default=str(ROOT / "tests" / "fixtures" / "workpal_updates"))
    fixtures_parser.set_defaults(func=_cmd_fixtures)

    target_parser = sub.add_parser("target-key", help="print the stable target key")
    target_parser.add_argument("--edition", required=True)
    target_parser.add_argument("--profile-id", required=True)
    target_parser.set_defaults(func=_cmd_target_key)

    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except (release.ReleaseError, ValueError) as exc:
        code = getattr(exc, "code", "RELEASE_ERROR")
        print(json.dumps({"ok": False, "code": code, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
