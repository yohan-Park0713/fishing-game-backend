"""Check the explicitly selected Learner Lab target without displaying its identity."""

from scripts.aws_validation import REGION, TABLE, connect, parser, run, target_settings


def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    settings = target_settings()
    if not args.aws:
        print(f"DRY RUN target={REGION}/{TABLE}; STS and DescribeTable not called")
        return
    connect(settings)
    print(f"PASS STS authenticated; {REGION}/{TABLE} ACTIVE On-demand, PK/SK String")


if __name__ == "__main__":
    run(main)
