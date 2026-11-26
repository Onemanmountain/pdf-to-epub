"""Normal CLI: v060 by default, with an explicit v050 fallback."""
import argparse


def main(argv=None):
    parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    parser.add_argument("--engine", choices=("v060", "v050"), default="v060")
    args, rest = parser.parse_known_args(argv)
    if args.engine == "v050":
        from .v050.__main__ import main as launch
    else:
        from .v060.__main__ import main as launch
    return launch(rest)


if __name__ == "__main__":
    raise SystemExit(main())
