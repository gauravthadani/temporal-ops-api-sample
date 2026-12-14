#!/usr/bin/env python3
"""
Creates a Temporal Cloud namespace with API key auth, then applies tags in a separate
UpdateNamespaceTags call. Each step polls GetAsyncOperation with the returned
async_operation_id until the operation reaches a terminal state.

Tags are applied separately because CreateNamespace rejects tags unless the caller is
an account owner or admin.

Flow:
  1. CreateNamespace (cloud API) — submit the namespace spec
  2. GetAsyncOperation (cloud API) — poll until terminal state
  3. UpdateNamespaceTags (cloud API) — upsert tags on the new namespace
  4. GetAsyncOperation (cloud API) — poll until terminal state
"""

import asyncio
import os
import sys
import time

from temporalio.api.cloud.cloudservice.v1 import (
    CreateNamespaceRequest,
    GetAsyncOperationRequest,
    UpdateNamespaceTagsRequest,
)
from temporalio.api.cloud.namespace.v1 import ApiKeyAuthSpec, NamespaceSpec
from temporalio.api.cloud.operation.v1 import AsyncOperation
from temporalio.client import CloudOperationsClient

CLOUD_API_VERSION = "v0.14.0"


async def connect(api_key: str):
    client = await CloudOperationsClient.connect(
        api_key=api_key,
        rpc_metadata={"temporal-cloud-api-version": CLOUD_API_VERSION},
    )
    return client.cloud_service


async def wait_for_operation(cloud_service, operation_id: str, label: str) -> None:
    """Polls GetAsyncOperation until terminal state; exits on anything but FULFILLED."""
    poll_interval = 5
    max_poll_interval = 10
    terminal_states = {
        AsyncOperation.STATE_FAILED,
        AsyncOperation.STATE_CANCELLED,
        AsyncOperation.STATE_FULFILLED,
        AsyncOperation.STATE_REJECTED,
    }
    submit_start = time.monotonic()
    print(f"\nPolling GetAsyncOperation for {label} until terminal state ...")

    while True:
        await asyncio.sleep(poll_interval)
        op_resp = await cloud_service.get_async_operation(
            GetAsyncOperationRequest(async_operation_id=operation_id)
        )
        op = op_resp.async_operation
        state_name = AsyncOperation.State.Name(op.state)
        print(f"  state={state_name}")

        if op.state in terminal_states:
            elapsed = time.monotonic() - submit_start
            if op.state == AsyncOperation.STATE_FULFILLED:
                print(f"{label} completed in {elapsed:.2f}s.")
                return
            print(
                f"\n{label} did not succeed after {elapsed:.2f}s. "
                f"state={state_name} failure_reason={op.failure_reason!r}"
            )
            sys.exit(1)

        poll_interval = min(poll_interval * 2, max_poll_interval)


async def create_namespace(
    api_key: str,
    namespace_name: str,
    region: str,
    retention_days: int,
    tags: dict[str, str],
) -> None:
    cloud_service = await connect(api_key)

    # Step 1: Submit CreateNamespace (without tags).
    print(f"Submitting CreateNamespace for '{namespace_name}' in '{region}' ...")
    create_resp = await cloud_service.create_namespace(
        CreateNamespaceRequest(
            spec=NamespaceSpec(
                name=namespace_name,
                regions=[region],
                retention_days=retention_days,
                api_key_auth=ApiKeyAuthSpec(enabled=True),
            ),
        )
    )
    namespace_id = create_resp.namespace
    print(
        f"CreateNamespace accepted. namespace={namespace_id} "
        f"async_operation_id={create_resp.async_operation.id}"
    )

    # Step 2: Wait for the namespace to be created.
    await wait_for_operation(cloud_service, create_resp.async_operation.id, "CreateNamespace")

    if not tags:
        return

    # Step 3: Upsert tags on the new namespace.
    print(f"\nSubmitting UpdateNamespaceTags for '{namespace_id}' with {tags} ...")
    tags_resp = await cloud_service.update_namespace_tags(
        UpdateNamespaceTagsRequest(
            namespace=namespace_id,
            tags_to_upsert=tags,
        )
    )
    print(f"UpdateNamespaceTags accepted. async_operation_id={tags_resp.async_operation.id}")

    # Step 4: Wait for the tags to be applied.
    await wait_for_operation(cloud_service, tags_resp.async_operation.id, "UpdateNamespaceTags")


if __name__ == "__main__":
    api_key = os.environ.get("TEMPORAL_CLOUD_API_KEY")
    if not api_key:
        print("ERROR: Set the TEMPORAL_CLOUD_API_KEY environment variable.")
        sys.exit(1)

    namespace = os.environ.get("TEMPORAL_NAMESPACE_NAME", "gaurav-ops-sample")
    region = os.environ.get("TEMPORAL_REGION", "aws-us-east-1")
    retention_days = int(os.environ.get("TEMPORAL_RETENTION_DAYS", "7"))

    # Tags as comma-separated key=value pairs, e.g. "owner=gaurav,env=dev".
    tags_env = os.environ.get("TEMPORAL_NAMESPACE_TAGS", "owner=gaurav,env=dev")
    tags = dict(pair.split("=", 1) for pair in tags_env.split(",") if pair)

    asyncio.run(
        create_namespace(
            api_key=api_key,
            namespace_name=namespace,
            region=region,
            retention_days=retention_days,
            tags=tags,
        )
    )
