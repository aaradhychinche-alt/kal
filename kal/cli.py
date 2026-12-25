"""Command line entry point.

    python -m kal "cancel my broadband, the router keeps dying, I am not paying for January"

For now this only reads the request back as a goal and says whether it has
enough to make a call. Once the Sarvam key exists, this is where the call gets
placed.
"""

import argparse
import json
import sys

from .config import ConfigError, has_sarvam_key, sarvam_api_key
from .goal import is_actionable, parse_goal


def build_parser():
    parser = argparse.ArgumentParser(
        prog="kal",
        description="Kal makes the phone call you have been avoiding.",
    )
    parser.add_argument("request", help="what you want sorted out, in your own words")
    parser.add_argument("--json", action="store_true", help="print the parsed goal as JSON")
    parser.add_argument(
        "--check-key",
        action="store_true",
        help="also check that a Sarvam API key is set",
    )
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    goal = parse_goal(args.request)

    if args.json:
        print(json.dumps(goal.as_dict(), indent=2))
    else:
        print(goal.describe())
        print("Ready to call: " + ("yes" if is_actionable(goal) else "no, needs an action and a subject"))

    if args.check_key:
        try:
            sarvam_api_key()
        except ConfigError as error:
            print("", file=sys.stderr)
            print(str(error), file=sys.stderr)
            return 2
        print("Sarvam key: present")

    if not is_actionable(goal):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
