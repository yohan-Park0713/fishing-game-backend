import json

import boto3
import pytest
from botocore import UNSIGNED
from botocore.config import Config
from botocore.exceptions import ClientError
from botocore.httpsession import URLLib3Session
from botocore.stub import Stubber
from scripts import aws_validation as shared
from scripts import (
    check_aws,
    cleanup_test_data,
    seed_test_data,
    verify_aws,
    verify_concurrency,
)

from fishing_game.config.dynamodb import DynamoDBSettings
from fishing_game.repository.dynamodb_mapping import decode_item, encode_item

RUN_ID = "1" * 32
OWNER = "2" * 32


@pytest.fixture(autouse=True)
def no_network(monkeypatch, tmp_path):
    def forbidden(*args, **kwargs):
        pytest.fail("AWS network access is prohibited in local script tests")

    monkeypatch.setattr(URLLib3Session, "send", forbidden)
    monkeypatch.setattr(shared, "RECORDS", tmp_path / "records")
    monkeypatch.setenv("FISHING_DYNAMODB_TABLE", shared.TABLE)
    monkeypatch.setenv("FISHING_DYNAMODB_REGION", shared.REGION)


@pytest.fixture
def clients(monkeypatch):
    session = boto3.Session()

    def forbidden(*args, **kwargs):
        pytest.fail("No credential provider should run")

    monkeypatch.setattr(session._session, "get_credentials", forbidden)
    config = Config(signature_version=UNSIGNED)
    return tuple(
        session.client(api, region_name=shared.REGION, config=config)
        for api in ("sts", "dynamodb")
    )


@pytest.fixture
def manifest():
    return shared.Manifest(shared.Catalog(RUN_ID), OWNER)


def table_description():
    return {
        "TableName": shared.TABLE,
        "TableStatus": "ACTIVE",
        "BillingModeSummary": {"BillingMode": "PAY_PER_REQUEST"},
        "TableArn": "arn:aws:dynamodb:us-east-1:000000000000:table/FishingGameDev",
        "KeySchema": [
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        "AttributeDefinitions": [
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
        ],
    }


def owner_get(stub, manifest, owner=None):
    key = manifest.catalog.marker()
    item = (
        {}
        if owner is None
        else {"Item": encode_item(key | {"validation_owner": owner})}
    )
    stub.add_response(
        "get_item",
        item,
        {"TableName": shared.TABLE, "Key": encode_item(key), "ConsistentRead": True},
    )


@pytest.mark.parametrize("sort_type", ["S", "N"])
def test_preflight_uses_sts_and_describe_validates_string_keys(clients, sort_type):
    sts, ddb = clients
    table = table_description()
    table["AttributeDefinitions"][1]["AttributeType"] = sort_type
    with Stubber(sts) as auth, Stubber(ddb) as store:
        auth.add_response("get_caller_identity", {"Account": "000000000000"}, {})
        store.add_response(
            "describe_table", {"Table": table}, {"TableName": shared.TABLE}
        )
        settings = DynamoDBSettings(shared.TABLE, shared.REGION)
        if sort_type == "S":
            shared.preflight(settings, sts, ddb)
        else:
            with pytest.raises(shared.ValidationFailure, match="key schema"):
                shared.preflight(settings, sts, ddb)
        auth.assert_no_pending_responses()
        store.assert_no_pending_responses()


@pytest.mark.parametrize(
    "variable, value",
    [
        ("FISHING_DYNAMODB_TABLE", "SomeoneElsesTable"),
        ("FISHING_DYNAMODB_REGION", "us-west-2"),
    ],
)
def test_wrong_target_is_rejected_even_during_preview(monkeypatch, variable, value):
    monkeypatch.setenv(variable, value)
    with pytest.raises(shared.ValidationFailure, match="development target"):
        seed_test_data.main(["--run-id", RUN_ID])


def test_default_is_dry_run_for_every_script(manifest, monkeypatch, capsys):
    for module in (
        check_aws,
        seed_test_data,
        cleanup_test_data,
        verify_aws,
        verify_concurrency,
    ):

        def fail(*args):
            pytest.fail("dry run must not create a client")

        monkeypatch.setattr(module, "connect", fail)

    check_aws.main([])
    for command in (seed_test_data, verify_aws, verify_concurrency):
        command.main(["--run-id", RUN_ID])
    assert not shared.RECORDS.exists()
    shared.create_or_load_manifest(manifest.catalog)
    cleanup_test_data.main(["--run-id", RUN_ID])
    assert capsys.readouterr().out.count("DRY RUN") == 5


def test_write_and_delete_require_explicit_confirmation():
    with pytest.raises(shared.ValidationFailure, match="together"):
        seed_test_data.main(
            ["--run-id", RUN_ID, "--apply", "--confirm-table", shared.TABLE]
        )
    with pytest.raises(shared.ValidationFailure, match="confirm-run"):
        cleanup_test_data.main(
            ["--run-id", RUN_ID, "--aws", "--delete", "--confirm-table", shared.TABLE]
        )


def test_catalog_uses_unique_keys_and_seeds_actual_types(manifest):
    catalog = manifest.catalog
    assert len(catalog.keys()) <= 100
    data = catalog.seed_items()
    assert sum("balance" in row for row in data) == 8
    assert sum("price" in row for row in data) == 4
    assert all(
        row["PK"].startswith(("USER#qa-", "MARKET#qa-", "POLICY#qa-")) for row in data
    )
    assert all(type(row["quantity"]) is int for row in data if "quantity" in row)
    assert sum("policy_version" in row for row in data) == 2
    assert {x["PK"] for x in catalog.keys()}.isdisjoint(
        {x["PK"] for x in shared.Catalog(OWNER).keys()}
    )


def test_seed_requests_all_absent_conditions_and_no_reseed(clients, manifest):
    _, ddb = clients
    request = seed_test_data.seed_request(manifest)
    actions = request["TransactItems"]
    assert len(actions) == len(manifest.catalog.keys())
    assert {next(iter(a.values()))["ConditionExpression"] for a in actions} == {
        "attribute_not_exists(#pk)"
    }
    assert sum("ConditionCheck" in a for a in actions) == len(
        manifest.catalog.dynamic_keys()
    )
    with Stubber(ddb) as stub:
        owner_get(stub, manifest)
        stub.add_response("transact_write_items", {}, request)
        owner_get(stub, manifest, OWNER)
        assert seed_test_data.seed(ddb, manifest) == "seeded"
        owner_get(stub, manifest, OWNER)
        assert seed_test_data.seed(ddb, manifest) == "already-seeded"
        stub.assert_no_pending_responses()


def test_seed_collision_without_confirmed_marker_fails(clients, manifest):
    _, ddb = clients
    with Stubber(ddb) as stub:
        owner_get(stub, manifest)
        stub.add_client_error(
            "transact_write_items",
            service_error_code="TransactionCanceledException",
            expected_params=seed_test_data.seed_request(manifest),
        )
        owner_get(stub, manifest)
        with pytest.raises(ClientError):
            seed_test_data.seed(ddb, manifest)
        stub.assert_no_pending_responses()


def test_cleanup_checks_marker_in_delete_and_uses_only_exact_catalog(clients, manifest):
    _, ddb = clients
    request = cleanup_test_data.cleanup_request(manifest)
    deletes = [action["Delete"] for action in request["TransactItems"]]
    assert [
        decode_item(command["Key"]) for command in deletes
    ] == manifest.catalog.keys()
    assert deletes[0]["ConditionExpression"] == "#owner = :owner"
    assert decode_item(deletes[0]["ExpressionAttributeValues"]) == {":owner": OWNER}
    with Stubber(ddb) as stub:
        owner_get(stub, manifest, OWNER)
        stub.add_response("transact_write_items", {}, request)
        cleanup_test_data.cleanup(ddb, manifest)
        stub.assert_no_pending_responses()


def test_cleanup_rejects_wrong_owner_without_transaction(clients, manifest):
    _, ddb = clients
    with Stubber(ddb) as stub:
        owner_get(stub, manifest, RUN_ID)
        with pytest.raises(shared.ValidationFailure, match="ownership marker"):
            cleanup_test_data.cleanup(ddb, manifest)
        stub.assert_no_pending_responses()


def test_manifest_rejects_foreign_key(manifest):
    shared.create_or_load_manifest(manifest.catalog)
    path = shared.manifest_path(RUN_ID)
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["keys"].append({"PK": "USER#team", "SK": "META"})
    path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(shared.ValidationFailure, match="exact key list"):
        shared.load_manifest(manifest.catalog)


@pytest.mark.parametrize(
    ("code", "message"),
    [
        ("ExpiredTokenException", "authentication expired"),
        ("AccessDeniedException", "permission denied"),
    ],
)
def test_sdk_errors_are_sanitized_and_distinguished(code, message):
    error = ClientError(
        {"Error": {"Code": code, "Message": "do-not-print"}}, "GetCallerIdentity"
    )
    actual = shared.safe_failure(error)
    assert message in actual
    assert "do-not-print" not in actual


def test_legacy_manifest_cleanup_keeps_original_scope(manifest, monkeypatch, tmp_path):
    monkeypatch.setattr(shared, "RECORDS", tmp_path)
    legacy = shared.Manifest(manifest.catalog, manifest.owner, version=1)
    import json

    shared.manifest_path(manifest.catalog.run_id).write_text(
        json.dumps(legacy.payload()), encoding="utf-8"
    )
    loaded = shared.load_manifest(manifest.catalog)
    cleanup = cleanup_test_data.cleanup_request(loaded)
    assert [
        decode_item(action["Delete"]["Key"]) for action in cleanup["TransactItems"]
    ] == legacy.keys()
    assert not any(key["SK"].startswith("DEX#") for key in legacy.keys())
    assert sum(key["SK"].startswith("DEX#") for key in manifest.keys()) == 2
    with pytest.raises(shared.ValidationFailure, match="new run ID"):
        shared.load_manifest(manifest.catalog, require_current=True)


def test_v2_manifest_cannot_authorize_writes_that_generate_ranking_items(
    manifest, monkeypatch, tmp_path
):
    import json

    monkeypatch.setattr(shared, "RECORDS", tmp_path)
    legacy = shared.Manifest(manifest.catalog, manifest.owner, version=2)
    shared.manifest_path(manifest.catalog.run_id).write_text(
        json.dumps(legacy.payload()), encoding="utf-8"
    )
    assert shared.load_manifest(manifest.catalog).keys() == legacy.keys()
    new_keys = {key["SK"] for key in manifest.keys()} - {
        key["SK"] for key in legacy.keys()
    }
    assert new_keys == {"RANK#catches"}
    with pytest.raises(shared.ValidationFailure, match="new run ID"):
        shared.load_manifest(manifest.catalog, require_current=True)
