"""Reused boto3 clients. Building one per call would dominate the runtime of a small Lambda."""

from functools import lru_cache

import boto3


@lru_cache(maxsize=16)
def client(name: str):
    return boto3.client(name)


@lru_cache(maxsize=2)
def table(name: str):
    return boto3.resource("dynamodb").Table(name)


def reset() -> None:
    client.cache_clear()
    table.cache_clear()
