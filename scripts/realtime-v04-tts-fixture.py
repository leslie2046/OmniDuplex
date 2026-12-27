#!/usr/bin/env python3
"""Interactive, short-lived staging-only PCM source for V04; no real TTS."""

import argparse
import asyncio
import json
import secrets
import sys

from realtime_paced_tts_fixture import (
    PacedTTSFixture, STAGING_DURATION_MS, STAGING_MODEL, STAGING_TTL_SECONDS,
)


async def staging(tty, *, ttl=STAGING_TTL_SECONDS):
    # TTL override is internal for tests only; CLI always uses the fixed cap.
    if type(ttl) not in (int, float) or not 0 < ttl <= STAGING_TTL_SECONDS:
        raise ValueError("Invalid staging fixture lifetime")
    token = "od_fixture_" + secrets.token_hex(32)
    fixture = PacedTTSFixture(duration_ms=STAGING_DURATION_MS, model=STAGING_MODEL,
                              staging_token=token)
    entered = False
    try:
        async with fixture:
            entered = True
            print("V04 staging test-only synthetic PCM provider; no real speech or billing.", flush=True)
            print("Provider preset: vLLM", flush=True)
            print(f"Base URL: {fixture.base_url}", flush=True)
            print(f"Model ID: {STAGING_MODEL}", flush=True)
            print("Voice: vivian | Language: Chinese | Instructions: empty", flush=True)
            print("9s / 20ms PCM16 24kHz mono; maximum 4 utterances, 8 connections, 2 concurrent.",
                  flush=True)
            print("Create a separate temporary test provider/app only. Keep this terminal open.",
                  flush=True)
            print("The disposable fixture-only API key appears once on your local terminal; "
                  "never include it in chat, logs or .env.test.", flush=True)
            tty.write("Fixture-only API key: " + token + "\n")
            tty.flush()
            del token
            print(f"Expires within {STAGING_TTL_SECONDS // 60} minutes; Ctrl-C stops immediately.", flush=True)
            await asyncio.sleep(ttl)
    finally:
        if entered:
            # The context closes connections and producer tasks before this
            # summary; no IDs, text, tokens, PCM data, or credentials appear.
            print("V04 fixture summary: " + json.dumps(fixture.summary(), sort_keys=True), flush=True)
            if fixture.server is None:
                print("V04 fixture stopped. Remove the temporary test provider/app binding.", flush=True)
            else:
                print("V04 fixture cleanup incomplete. Stop the process; remove the test binding.", flush=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--confirm-staging", action="store_true",
                        help="Confirm this is an isolated staging host/test application")
    args = parser.parse_args(argv)
    if not args.confirm_staging:
        parser.error("--confirm-staging is required; never use a production application")
    if not sys.stdin.isatty():
        parser.error("An interactive terminal is required; non-TTY runs are prohibited")
    try:
        tty = open("/dev/tty", "w", encoding="utf-8")
    except OSError:
        parser.error("A local controlling terminal is required")
    with tty:
        if not tty.isatty():
            parser.error("A local controlling terminal is required")
        try:
            asyncio.run(staging(tty))
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
