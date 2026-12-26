"""Command line entry point.

    python -m kal "cancel my broadband, the router keeps dying, I am not paying for January"
    python -m kal --audio note.m4a

For now this reads the request back as a goal and says whether it has enough
to make a call. Once the Sarvam key exists, the audio path runs the voice note
through Saaras, and the call itself gets placed from here.
"""

import argparse
import json
import sys

from .config import ConfigError, sarvam_api_key
from .goal import is_actionable, parse_goal
from .speech import SpeechError, transcribe


def build_parser():
    parser = argparse.ArgumentParser(
        prog="kal",
        description="Kal makes the phone call you have been avoiding.",
    )
    parser.add_argument("request", nargs="?", help="what you want sorted out, in your own words")
    parser.add_argument("--audio", metavar="PATH", help="a voice note to transcribe with Saaras first")
    parser.add_argument(
        "--mode",
        default="translate",
        choices=["translate", "translit", "transcribe", "codemix", "verbatim"],
        help="how Saaras returns the words: translate (English, the default), "
        "translit (Latin Hinglish), transcribe (native script)",
    )
    parser.add_argument("--json", action="store_true", help="print the parsed goal as JSON")
    parser.add_argument(
        "--check-key",
        action="store_true",
        help="also check that a Sarvam API key is set",
    )
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)

    if not args.request and not args.audio:
        parser.error("give a request in words, or --audio with a file")

    request = args.request or ""
    if args.audio:
        try:
            transcription = transcribe(args.audio, mode=args.mode)
        except ConfigError as error:
            print(str(error), file=sys.stderr)
            return 2
        except SpeechError as error:
            print("Could not transcribe that audio: " + str(error), file=sys.stderr)
            return 2
        request = transcription.text
        if not args.json:
            print("Heard: " + (request or "(nothing)"))

    goal = parse_goal(request)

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
