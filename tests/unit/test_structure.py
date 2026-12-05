import importlib

import pytest


@pytest.mark.parametrize(
    "layer", ["handler", "service", "repository", "model", "config", "common"]
)
def test_layer_is_importable(layer):
    assert (
        importlib.import_module(f"fishing_game.{layer}").__name__
        == f"fishing_game.{layer}"
    )


@pytest.mark.parametrize("operation", ["fishing", "sell", "upgrade", "market_price"])
def test_unconfigured_handler_denies_without_aws(operation, monkeypatch):
    import boto3
    import botocore.session

    def unexpected_aws_call(*args, **kwargs):
        pytest.fail("An unconfigured handler must not create an AWS client or resource")

    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")
    monkeypatch.setattr(boto3, "client", unexpected_aws_call)
    monkeypatch.setattr(boto3, "resource", unexpected_aws_call)
    monkeypatch.setattr(botocore.session.Session, "create_client", unexpected_aws_call)
    module = importlib.import_module(f"fishing_game.handler.{operation}")
    response = module.lambda_handler({}, None)
    assert response["ok"] is False
    assert response["error_code"] == "authentication_required"
