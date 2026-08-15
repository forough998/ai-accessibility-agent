"""
Quick single-page check for the SC 1.1.1 module only.

Runs just wcag_1_1_1 on one URL (no full agent, no other SCs) and prints the
flagged images, to check whether decorative images are correctly
NOT flagged and genuinely informative ones still are.
"""

import os
import sys

from src.agent.non_text_content import wcag_1_1_1


def main() -> None:
    if len(sys.argv) < 2:
        print("usage: python -m src.evaluation.check_111 <url>")
        return

    if not os.getenv("OPENAI_API_KEY", "").strip():
        print("[!] OPENAI_API_KEY is not set. The AI quality layer (where the fix "
              "lives) will be skipped, so this will NOT test the decorative fix.\n")

    url = sys.argv[1]
    issues = wcag_1_1_1(url)

    targets = []
    for rule in issues:
        for t in rule.get("targets", []):
            targets.append(t)

    print(f"URL: {url}")
    print(f"1.1.1 flagged elements: {len(targets)}\n")

    for t in targets:
        d = t.get("details", {}) or {}
        subs = d.get("sub_issues", []) or []
        alt = subs[0].get("alt") if subs else None
        print("-" * 70)
        print("failure   :", t.get("failure_code"), "| detection:", d.get("detection"))
        print("alt       :", repr(alt))
        print("src       :", t.get("src"))
        print("reason    :", d.get("reason"))

    # Highlight the AI (LLM-decided) ones separately - those are what the fix affects.
    ai = [t for t in targets if (t.get("details", {}) or {}).get("detection") == "llm"]
    print("\n" + "=" * 70)
    print(f"LLM-decided (AI) flags: {len(ai)}  <- these are what the decorative fix changes")


if __name__ == "__main__":
    main()
