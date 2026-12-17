"""The template is checked against what the code really does."""

from fnmatch import fnmatch

import pytest
import yaml

from sentineldata.local.platform import ROOT, TASKS
from sentineldata.local.scenarios import SCENARIOS, run_scenario


class _Cfn(yaml.SafeLoader):
    pass


def _tag(loader, suffix, node):
    if isinstance(node, yaml.ScalarNode):
        return f"{suffix}:{node.value}"
    return {
        suffix: loader.construct_sequence(node, deep=True)
        if isinstance(node, yaml.SequenceNode)
        else loader.construct_mapping(node, deep=True)
    }


_Cfn.add_multi_constructor("!", _tag)
RESOURCES = yaml.load((ROOT / "template.yaml").read_text(), Loader=_Cfn)["Resources"]  # noqa: S506
IAM_NAME = {
    "s3:HeadObject": "s3:GetObject",
    "s3:ListObjectsV2": "s3:ListBucket",
    "s3:CopyObject": "s3:PutObject",
    "stepfunctions:StartExecution": "states:StartExecution",
}


def as_list(value):
    return value if isinstance(value, list) else [value]


def allowed(function: str, action: str, resource: str) -> bool:
    for policy in RESOURCES[f"{function}Function"]["Properties"]["Policies"]:
        for statement in as_list(policy.get("Statement", [])):
            if action not in as_list(statement["Action"]):
                continue
            for target in as_list(statement["Resource"]):
                if action == "s3:ListBucket" and target == "GetAtt:LakeBucket.Arn":
                    return True
                if (
                    action.startswith("s3:")
                    and target.startswith("Sub:${LakeBucket.Arn}/")
                    and fnmatch(resource, target.split("}/", 1)[1])
                ):
                    return True
                if action.startswith("dynamodb:") and target == (
                    "Sub:${StateTable.Arn}/index/gsi1" if resource else "GetAtt:StateTable.Arn"
                ):
                    return True
                if action.startswith(("sns:", "states:")):
                    return True
    return False


@pytest.fixture(scope="module")
def calls():
    """Every AWS call the handlers make across all scenarios."""
    return {c for name in SCENARIOS for c in run_scenario(name)["calls"] if c[0] != "outside"}


def test_every_aws_call_is_covered_by_the_iam_policy(calls):
    missing = {(f, IAM_NAME.get(a, a), r) for f, a, r in calls if not allowed(f, IAM_NAME.get(a, a), r)}
    assert missing == set()
    assert {f for f, _, _ in calls} == {*TASKS, "Ingest", "Freshness", "Api"}


def test_no_policy_uses_a_bare_wildcard():
    for name, resource in RESOURCES.items():
        for policy in as_list(resource["Properties"].get("Policies", [])):
            for statement in as_list(policy.get("Statement", [])):
                assert "*" not in as_list(statement["Resource"]), name
                assert not any(a.endswith("*") for a in as_list(statement["Action"])), name


def test_handlers_named_in_the_template_exist():
    from importlib import import_module

    for resource in RESOURCES.values():
        if resource["Type"] == "AWS::Serverless::Function":
            module, function = resource["Properties"]["ImageConfig"]["Command"][0].rsplit(".", 1)
            assert callable(getattr(import_module(module), function))


def test_every_api_route_is_deployed():
    from sentineldata.handlers.api import ROUTES

    events = RESOURCES["ApiFunction"]["Properties"]["Events"].values()
    assert {f"{e['Properties']['Method']} {e['Properties']['Path']}" for e in events} == set(ROUTES)
