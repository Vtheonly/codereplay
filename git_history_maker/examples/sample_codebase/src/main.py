"""Command-line entry point for the sample codebase."""

from __future__ import annotations

import argparse

from .core import Calculator, slugify, title_case


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="sample", description="Sample CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    calc = sub.add_parser("calc", help="Run a calculator operation")
    calc.add_argument("op", choices=["add", "subtract", "multiply", "divide"])
    calc.add_argument("a", type=float)
    calc.add_argument("b", type=float)

    sub.add_parser("slug", help="Slugify a string").add_argument("value")
    sub.add_parser("title", help="Title-case a string").add_argument("value")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "calc":
        calc = Calculator()
        op = getattr(calc, args.op)
        print(op(args.a, args.b))
    elif args.command == "slug":
        print(slugify(args.value))
    elif args.command == "title":
        print(title_case(args.value))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
