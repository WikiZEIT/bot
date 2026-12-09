#!/usr/bin/env python
"""CLI wrapper around `script_usage.count_installations` — how many users'
skin scripts actually load a given user script, via a live (not
commented-out) `importScript(...)` or `mw.loader.load(...)` call.

Usage:
    ./usage.py "Wikipedysta:Jcubic/citationHelper.js"
    ./usage.py "Wikipedysta:Jcubic/citationHelper.js" --db bot.db
"""

import argparse
import os

import db
import script_usage


def main():
    parser = argparse.ArgumentParser(
        description="Count users who load a given user script (importScript/mw.loader.load)."
    )
    parser.add_argument('title', help="Target script page title, e.g. 'Wikipedysta:Jcubic/citationHelper.js'")
    parser.add_argument('--db', default='bot.db')
    args = parser.parse_args()

    db.DB_DIR = os.path.dirname(args.db) or '.'
    db.DB_PATH = args.db

    count, pages = script_usage.count_installations(args.title)

    print(f"Skrypt: {args.title}")
    print(f"Liczba użytkowników: {count}")
    print(f"Liczba stron: {len(pages)}")
    for page in sorted(pages):
        print(f"  {page}")


if __name__ == '__main__':
    main()
