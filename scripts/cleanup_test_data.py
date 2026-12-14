"""Delete the exact keys of one owned test run in a single transaction."""

import hashlib
import json

from fishing_game.repository.dynamodb_mapping import encode_item
from scripts.aws_validation import (
    TABLE,
    Catalog,
    Manifest,
    allow_change,
    connect,
    load_manifest,
    parser,
    record,
    require_owner,
    run,
    target_settings,
)


def cleanup_request(manifest: Manifest) -> dict:
    catalog = manifest.catalog
    keys = manifest.keys()
    marker, *data = keys
    return {
        "ClientRequestToken": hashlib.sha256(
            f"cleanup:{catalog.run_id}:{manifest.owner}".encode()
        ).hexdigest()[:32],
        "TransactItems": [
            {
                "Delete": {
                    "TableName": TABLE,
                    "Key": encode_item(marker),
                    "ConditionExpression": "#owner = :owner",
                    "ExpressionAttributeNames": {"#owner": "validation_owner"},
                    "ExpressionAttributeValues": encode_item(
                        {":owner": manifest.owner}
                    ),
                }
            },
            *(
                {"Delete": {"TableName": TABLE, "Key": encode_item(key)}}
                for key in data
            ),
        ],
    }


def cleanup(client, manifest: Manifest) -> None:
    require_owner(client, manifest)
    client.transact_write_items(**cleanup_request(manifest))


def main(argv=None):
    args = parser(__doc__, change="delete").parse_args(argv)
    settings = target_settings()
    catalog = Catalog(args.run_id)
    apply = allow_change(args, "delete", catalog)
    manifest = load_manifest(catalog)
    if not apply:
        print(f"DRY RUN cleanup {catalog.run_id}")
        print(json.dumps(manifest.payload()["keys"], ensure_ascii=False, indent=2))
        return
    client = connect(settings)
    record(catalog, "cleanup", "started")
    try:
        cleanup(client, manifest)
    except Exception:
        record(catalog, "cleanup", "failed-or-unconfirmed")
        raise
    record(catalog, "cleanup", "completed")
    print(
        f"PASS cleanup {catalog.run_id}: {len(manifest.keys())} tracked keys requested"
    )


if __name__ == "__main__":
    run(main)
