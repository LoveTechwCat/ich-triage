"""ai-worker run | timings"""
import argparse
import logging
import sys

from . import config as settings


def main():
    parser = argparse.ArgumentParser(prog="ai-worker", description="ICH AI worker")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("run", help="run intake and jobs until stopped")
    timings = commands.add_parser("timings", help="time per job, from the last CT instance to the SR in the PACS")
    timings.add_argument("--since", help="only jobs received at or after this ISO time")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s", stream=sys.stdout)
    logging.getLogger("highdicom").setLevel(logging.WARNING)
    try:
        config = settings.load()
    except settings.ConfigError as error:
        logging.critical("refusing to start: %s", error)
        sys.exit(2)
    if args.command == "run":
        from .worker import Worker
        Worker(config).run()
    else:
        from .timings import report
        report(config.database_url, args.since)


if __name__ == "__main__":
    main()
