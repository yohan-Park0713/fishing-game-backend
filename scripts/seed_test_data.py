"""Atomically reserve and seed one test run."""

import hashlib
import json

from botocore.exceptions import BotoCoreError, ClientError

from fishing_game.repository.dynamodb_mapping import encode_item
from scripts.aws_validation import (
    TABLE,
    Catalog,
    Manifest,
    ValidationFailure,
    allow_change,
    check_owner,
    connect,
    create_or_load_manifest,
    manifest_path,
    parser,
    record,
    run,
    target_settings,
)


def seed_request(manifest: Manifest) -> dict:
    catalog = manifest.catalog
    manifest.keys()
    condition = {
        "TableName": TABLE,
        "ConditionExpression": "attribute_not_exists(#pk)",
        "ExpressionAttributeNames": {"#pk": "PK"},
    }
    items = [
        catalog.marker() | {"validation_owner": manifest.owner},
        *catalog.seed_items(),
    ]
    return {
        "ClientRequestToken": hashlib.sha256(
            f"seed:{catalog.run_id}:{manifest.owner}".encode()
        ).hexdigest()[:32],
        "TransactItems": [
            *({"Put": condition | {"Item": encode_item(item)}} for item in items),
            *(
                {"ConditionCheck": condition | {"Key": encode_item(key)}}
                for key in catalog.dynamic_keys(version=manifest.version)
            ),
        ],
    }


def seed(client, manifest: Manifest) -> str:
    if check_owner(client, manifest):
        return "already-seeded"
    try:
        client.transact_write_items(**seed_request(manifest))
    except (ClientError, BotoCoreError):
        if check_owner(client, manifest):
            return "confirmed-after-error"
        raise
    if not check_owner(client, manifest):
        raise ValidationFailure(
            "Seed response received but run ownership could not be confirmed"
        )
    return "seeded"


def main(argv=None):
    args = parser(__doc__, change="apply").parse_args(argv)
    settings = target_settings()
    catalog = Catalog(args.run_id)
    keys = catalog.keys()
    if not allow_change(args, "apply", catalog):
        print(f"DRY RUN seed {catalog.run_id} keys={len(keys)}")
        print(json.dumps(keys, ensure_ascii=False, indent=2))
        return

    client = connect(settings)
    manifest = create_or_load_manifest(catalog)
    audit = manifest_path(catalog.run_id).with_suffix(".jsonl")
    if audit.exists():
        with audit.open(encoding="utf-8") as source:
            if any(json.loads(line).get("phase") == "cleanup" for line in source):
                raise ValidationFailure("Cleanup has started; choose a new run ID")
    record(catalog, "seed", "started")
    try:
        outcome = seed(client, manifest)
    except Exception:
        record(catalog, "seed", "failed-or-unconfirmed")
        raise
    record(catalog, "seed", outcome)
    print(
        f"PASS seed {catalog.run_id}: {outcome}; manifest={manifest_path(catalog.run_id).name}"
    )


if __name__ == "__main__":
    run(main)
