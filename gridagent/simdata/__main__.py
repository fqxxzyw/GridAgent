import argparse
import json
from datetime import date
from pathlib import Path

from .build import DEFAULT_DATE, DEFAULT_PATH, DEFAULT_SEED, generate
from .verify import verify


def main():
    parser = argparse.ArgumentParser(description="合成配网业务日，默认不调用外部系统")
    sub = parser.add_subparsers(dest="action", required=True)
    create = sub.add_parser("generate", help="在新目录生成数据并校验")
    create.add_argument("--output", type=Path, default=DEFAULT_PATH)
    create.add_argument("--date", type=date.fromisoformat, default=DEFAULT_DATE)
    create.add_argument("--seed", type=int, default=DEFAULT_SEED)
    for key in ["verify", "mysql-load", "mysql-check"]:
        cmd = sub.add_parser(key)
        cmd.add_argument("--input", type=Path, default=DEFAULT_PATH)
        if key.startswith("mysql"):
            cmd.add_argument("--env", type=Path, default=Path(".runtime/cluster/stack.env"))
    args = parser.parse_args()
    if args.action == "generate":
        result = generate(args.output, args.date, args.seed)
    elif args.action == "verify":
        result = verify(args.input)
    else:
        from .mysql import publish

        result = publish(args.input, args.env, check_only=args.action == "mysql-check")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
