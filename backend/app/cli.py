"""Helpers shared by the command-line tools."""

import logging
import sys

from app.llm.client import LlmClient


def set_up(verbose: bool = False) -> None:
    # Windows consoles default to a code page without the rupee sign.
    sys.stdout.reconfigure(encoding="utf-8")
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")
    logging.getLogger("app").setLevel(logging.INFO if verbose else logging.WARNING)


def print_quota(client: LlmClient) -> None:
    print(f"\nRemaining today for {client.model}: {client.remaining_today()} of {client.limits.rpd} calls "
          f"(resets {client.store.reset_time():%d %b, %H:%M}).")
