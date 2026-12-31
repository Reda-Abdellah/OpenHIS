"""
`opm config`: opm runs this file in the container of the admin service.

No token: who can run a command in this container already controls the server.
"""
import sys

from fastapi import HTTPException

from routers.config import get_config, list_config, set_config

OPERATOR = {"preferred_username": "opm"}  # the author in the audit log


def main(args: list[str]) -> None:
    """list | get KEY | set KEY VALUE"""
    action, *rest = args
    try:
        if action == "list":
            rows = list_config(OPERATOR)
        elif action == "get":
            rows = [get_config(rest[0], OPERATOR)]
        else:
            rows = [set_config(rest[0], {"value": rest[1]}, OPERATOR)]
    except HTTPException as error:
        sys.exit(f"  {error.detail}")
    for row in rows:
        print(f"  {row['key']} = {row['value']}")


if __name__ == "__main__":
    main(sys.argv[1:])
