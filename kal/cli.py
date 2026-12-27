"""Command line entry point.

    python -m kal "cancel my broadband, the router keeps dying, I am not paying for January"
    python -m kal --audio note.m4a

For now this reads the request back as a goal and says whether it has enough
to make a call. Once the Sarvam key exists, the audio path runs the voice note
through Saaras, and the call itself gets placed from here.

A voice note can be left in any language Saaras knows. The CLI says which one it
heard, and which language the answer and the reminder will be spoken in, because
those are not always the same: Saaras hears more languages than Bulbul can speak.
"""

import argparse
import json
import sys

from . import languages, transliterate
from .agents import CallError, place_call
from .config import ConfigError, sarvam_api_key
from .decide import DecisionError, decide, sharpen
from .dialogue import DialogueError, opening_line, read_reading
from .goal import Goal, is_actionable, parse_goal
from .ivr import IvrError, IvrSession, parse_menu, review_call
from .reminder import speak_reminder
from .speech import SpeechError, transcribe
from .translate import TranslateError
from .transliterate import TransliterateError
from .vision import VisionError, read_tasks
from .voice import VoiceError


def build_parser():
    parser = argparse.ArgumentParser(
        prog="kal",
        description="Kal makes the phone call you have been avoiding.",
    )
    parser.add_argument("request", nargs="?", help="what you want sorted out, in your own words")
    parser.add_argument("--audio", metavar="PATH", help="a voice note to transcribe with Saaras first")
    parser.add_argument(
        "--photo",
        metavar="PATH",
        help="a photo or PDF of a handwritten list, read into chores with Sarvam Vision",
    )
    parser.add_argument(
        "--mode",
        default="translate",
        choices=["translate", "translit", "transcribe", "codemix", "verbatim"],
        help="how Saaras returns the words: translate (English, the default), "
        "translit (Latin Hinglish), transcribe (native script)",
    )
    parser.add_argument(
        "--language",
        metavar="CODE",
        help="answer and speak in this language instead of the one the note was left in",
    )
    parser.add_argument(
        "--reminder-language",
        metavar="CODE",
        help="speak the reminder in this language instead of the note's own",
    )
    parser.add_argument(
        "--reminder-out",
        metavar="PATH",
        help="write the spoken reminder to this file as WAV",
    )
    parser.add_argument("--json", action="store_true", help="print the parsed goal as JSON")
    parser.add_argument(
        "--decide",
        action="store_true",
        help="ask Sarvam Prism whether this note needs a call at all, and what it wants done",
    )
    parser.add_argument(
        "--opening",
        action="store_true",
        help="say the first line Kal speaks on the call, written by the 105B in the note's language",
    )
    parser.add_argument(
        "--call",
        action="store_true",
        help="place the call through Sarvam Voice Agents instead of stopping at the goal",
    )
    parser.add_argument(
        "--to",
        metavar="NUMBER",
        help="the number to dial for --call, in E.164 such as +918041234567",
    )
    parser.add_argument(
        "--ivr",
        metavar="PATH",
        help="a menu the machine said, or a call transcript as JSON, to decide what Kal would press "
        "(use - to read it from stdin)",
    )
    parser.add_argument(
        "--check-key",
        action="store_true",
        help="also check that a Sarvam API key is set",
    )
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)

    if not args.request and not args.audio and not args.photo:
        parser.error("give a request in words, or --audio or --photo with a file")

    if args.photo:
        return _photo(args)

    request = args.request or ""
    heard = ""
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
        heard = transcription.language
        if not args.json:
            print("Heard: " + (request or "(nothing)"))
            if heard:
                print("Language: " + languages.describe(heard) + _confidence(transcription.language_probability))

    asked = args.language or heard
    speaking, fell_back = languages.answer_language(asked)
    if not args.json and asked:
        if fell_back:
            print(
                "Answering in %s: %s can be read, but the voice cannot speak it."
                % (speaking.describe(), languages.describe(asked))
            )
        else:
            print("Answering in: " + speaking.describe())

    if request and args.language and transliterate.needs_transliteration(request, args.language):
        try:
            written = transliterate.to_native(request, args.language)
        except (ConfigError, TransliterateError) as error:
            print("Could not read that typed note: " + str(error), file=sys.stderr)
            return 2
        if not args.json:
            print("Typed note in " + languages.describe(written.target_language) + ": " + written.text)
        request = written.text

    goal = parse_goal(request)

    decision = None
    if args.decide:
        try:
            decision = decide(request)
        except (ConfigError, DecisionError) as error:
            print("Could not ask Prism: " + str(error), file=sys.stderr)
            return 2
        goal = sharpen(goal, decision)
        if not args.json:
            print("Prism: " + decision.describe())

    if is_actionable(goal) and not args.ivr:
        # Everything the person said, not only the four fields the call is shaped by.
        try:
            reading = read_reading(request, language=asked or None)
            goal.points = reading.points
            if reading.subject:
                goal.subject = reading.subject
            if reading.reason:
                goal.reason = reading.reason
        except (ConfigError, DialogueError) as error:
            if not args.json:
                print("Could not list the points (%s); the call goes ahead with the goal alone."
                      % error, file=sys.stderr)

    if args.json:
        print(json.dumps(goal.as_dict(), indent=2))
    else:
        print(goal.describe())
        if decision is not None and decision.verdict == "no call":
            print("Ready to call: no, Prism read this note as something other than a request for a call")
        else:
            print("Ready to call: " + ("yes" if is_actionable(goal) else "no, needs an action and a subject"))

    if args.check_key:
        try:
            sarvam_api_key()
        except ConfigError as error:
            print("", file=sys.stderr)
            print(str(error), file=sys.stderr)
            return 2
        print("Sarvam key: present")

    if args.ivr:
        return _ivr(args, goal, asked or None)


    if args.opening:
        if not is_actionable(goal):
            print("No opening line: the goal is not clear enough to say out loud.", file=sys.stderr)
            return 1
        try:
            reply = opening_line(goal.brief(), language=asked or None)
        except (ConfigError, DialogueError) as error:
            print("Could not write the opening line: " + str(error), file=sys.stderr)
            return 2
        if args.json:
            print(json.dumps({
                "opening": reply.text,
                "language": reply.language or (asked or ""),
                "input_tokens": reply.input_tokens,
                "output_tokens": reply.output_tokens,
                "cost_inr": round(reply.cost_inr(), 6),
            }, indent=2, ensure_ascii=False))
        else:
            where = languages.describe(reply.language) if reply.language else "the note's own language"
            print("Kal opens with, in %s: %s" % (where, reply.text))
            print("105B: %d in, %d out tokens, Rs %.5f"
                  % (reply.input_tokens, reply.output_tokens, reply.cost_inr()))

    if args.call:
        if not args.to:
            parser.error("--call needs --to with the number to dial")
        if decision is not None and decision.verdict == "no call":
            print(
                "Not calling: Prism read this note as something other than a request for a call.",
                file=sys.stderr,
            )
            return 1
        if not is_actionable(goal):
            print("Not calling: the goal needs an action and a subject first.", file=sys.stderr)
            return 1
        opening = ""
        try:
            opening = opening_line(goal.brief(), language=asked or None).text
            print("Kal opens with: " + opening)
        except (ConfigError, DialogueError) as error:
            print(
                "No opening line from the 105B (%s); the call will use the goal sentence instead."
                % error,
                file=sys.stderr,
            )
        try:
            attempt = place_call(
                goal, args.to, language=asked or None, opening_line=opening or None
            )
        except (ConfigError, CallError) as error:
            sys.stdout.flush()
            print("Could not place the call:", file=sys.stderr)
            print(str(error), file=sys.stderr)
            return 2
        print("Call placed: attempt " + attempt.attempt_id)

    if args.reminder_language or args.reminder_out:
        if not is_actionable(goal):
            print("No reminder: the goal is not clear enough to summarise.", file=sys.stderr)
            return 1
        try:
            reminder = speak_reminder(
                goal.sentence(),
                text_language="en-IN",
                reminder_language=args.reminder_language or heard or "en-IN",
            )
        except (ConfigError, TranslateError, VoiceError) as error:
            print("Could not speak the reminder: " + str(error), file=sys.stderr)
            return 2
        if not args.json:
            print("Reminder (" + languages.describe(reminder.language) + "): " + reminder.text)
            if reminder.translated:
                print("Translated into it, so the words are not the note's own.")
        if args.reminder_out:
            reminder.save(args.reminder_out)
            if not args.json:
                print("Audio: " + args.reminder_out)

    if not is_actionable(goal):
        return 1
    return 0


def _ivr(args, goal, language):
    """One turn of the machine, or a whole finished call, through the IVR component."""
    try:
        if args.ivr == "-":
            raw = sys.stdin.read()
        else:
            with open(args.ivr, encoding="utf-8") as handle:
                raw = handle.read()
    except OSError as error:
        print("Could not read that menu: " + str(error), file=sys.stderr)
        return 2

    try:
        payload = json.loads(raw)
    except ValueError:
        payload = None

    try:
        if isinstance(payload, dict) and "interaction_transcript" in payload:
            review = review_call(payload["interaction_transcript"], goal, language=language)
            if args.json:
                print(json.dumps({
                    "menus": review.menus,
                    "presses": review.presses,
                    "ended": review.ended,
                    "stuck_at": review.stuck_at,
                }, indent=2, ensure_ascii=False))
            else:
                print(review.summary())
            return 0

        menu = parse_menu(raw)
        session = IvrSession(goal, language=language)
        move = session.next_move(raw)
    except (ConfigError, IvrError) as error:
        sys.stdout.flush()
        print("Could not decide what to press: " + str(error), file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps({
            "menu": menu.describe(),
            "options": [{"key": option.key, "text": option.text, "language": option.language}
                        for option in menu.options],
            "asks_for_digits": menu.asks_for_digits,
            "move": {"kind": move.kind, "key": move.key, "because": move.because},
        }, indent=2, ensure_ascii=False))
    else:
        print("Menu: " + menu.describe())
        print("Kal: " + move.describe())
    return 0


def _photo(args):
    """A page of handwriting in, one call goal per chore out."""
    try:
        reading = read_tasks(args.photo)
    except (ConfigError, VisionError) as error:
        print("Could not read that page: " + str(error), file=sys.stderr)
        return 2

    goals = [
        Goal(action=task.action, subject=task.subject, reason=task.reason,
             months=[task.when] if task.when else [])
        for task in reading.tasks
    ]

    if not args.json:
        print("Pages read: %d | chores found: %d" % (reading.pages, len(goals)))
        for task in reading.tasks:
            print(" - " + task.as_goal_line())
    else:
        print(json.dumps({"pages": reading.pages, "tasks": [task.raw for task in reading.tasks]}, indent=2))

    if (args.reminder_language or args.reminder_out) and goals:
        try:
            reminder = speak_reminder(
                goals[0].sentence(),
                text_language="en-IN",
                reminder_language=args.reminder_language or "en-IN",
            )
        except (ConfigError, TranslateError, VoiceError) as error:
            print("Could not speak the reminder: " + str(error), file=sys.stderr)
            return 2
        if not args.json:
            print("Reminder (" + languages.describe(reminder.language) + "): " + reminder.text)
        if args.reminder_out:
            reminder.save(args.reminder_out)
            if not args.json:
                print("Audio: " + args.reminder_out)

    return 0 if goals else 1


def _confidence(probability):
    """How sure Saaras was, when it said. Silent when the field was missing."""
    if not probability:
        return ""
    return " ({:.0%} sure)".format(probability)


if __name__ == "__main__":
    raise SystemExit(main())
