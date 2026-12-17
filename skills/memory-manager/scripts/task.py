"""Add a planned or Misc task, or close a verified numbered task as coordinator."""

import argparse
import sys

sys.dont_write_bytecode = True
from memory import update_task


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    add = actions.add_parser("add", help="Add a task to Open")
    add.add_argument("plan", help="Plan number or Misc for work without a plan")
    add.add_argument("description")
    done = actions.add_parser("done", help="Complete an exact task ID after verification")
    done.add_argument("task_id")
    done.add_argument("--summary")
    args = parser.parse_args()
    try:
        if args.action == "add":
            message = update_task("add", args.plan, args.description)
        else:
            message = update_task("done", args.task_id, args.summary)
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")
    print(message)


if __name__ == "__main__":
    main()
