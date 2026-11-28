"""Tests for deployment management, preflight verification, and state transitions."""

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.deployment import DeploymentJob
from app.models.firmware import FirmwareRelease


@pytest.mark.asyncio
async def test_deployment_preflight(
    client: AsyncClient, test_esp32_device, db_session: AsyncSession, operator_headers, admin_user
):
    # Create approved release
    rel = FirmwareRelease(
        version="1.1.0",
        mcu_family="esp32",
        target_boards=["esp32-wroom-32"],
        file_path="./test.bin",
        file_size=1024,
        sha256="abcdef1234567890abcdef1234567890abcdef1234567890abcdef1234567890",
        is_approved=True,
        created_by=admin_user.id,
    )
    db_session.add(rel)
    await db_session.commit()

    resp = await client.post(
        "/api/deployments/preflight",
        json={"device_ids": [test_esp32_device.id], "release_id": rel.id},
        headers=operator_headers,
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["all_compatible"] is True
    assert "confirmation_token" in data
    assert len(data["results"]) == 1
    assert data["results"][0]["compatible"] is True


@pytest.mark.asyncio
async def test_deployment_creation_requires_valid_confirmation_token(
    client: AsyncClient, test_esp32_device, db_session: AsyncSession, operator_headers, admin_user
):
    # Unapproved release
    rel = FirmwareRelease(
        version="1.1.0",
        mcu_family="esp32",
        target_boards=["esp32-wroom-32"],
        file_path="./test_unapproved.bin",
        file_size=1024,
        sha256="1111111111111111111111111111111111111111111111111111111111111111",
        is_approved=False,
        created_by=admin_user.id,
    )
    db_session.add(rel)
    await db_session.commit()

    resp = await client.post(
        "/api/deployments",
        json={
            "device_ids": [test_esp32_device.id],
            "release_id": rel.id,
            "confirmation_token": "invalid_fake_token",
        },
        headers=operator_headers,
    )
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_deployment_cancel_safe_vs_unsafe(
    client: AsyncClient, test_esp32_device, db_session: AsyncSession, operator_headers, admin_user
):
    # Create approved release
    rel = FirmwareRelease(
        version="1.2.0",
        mcu_family="esp32",
        target_boards=["esp32-wroom-32"],
        file_path="./test_cancel.bin",
        file_size=1024,
        sha256="2222222222222222222222222222222222222222222222222222222222222222",
        is_approved=True,
        created_by=admin_user.id,
    )
    db_session.add(rel)
    await db_session.commit()

    # 1. Safe cancel in queued state
    job1 = DeploymentJob(
        device_id=test_esp32_device.id,
        release_id=rel.id,
        state="queued",
        target_version="1.2.0",
        requested_by=admin_user.id,
    )
    db_session.add(job1)
    await db_session.commit()

    c_resp = await client.post(
        f"/api/deployments/{job1.id}/cancel",
        json={"reason": "Operator requested abort"},
        headers=operator_headers,
    )
    assert c_resp.status_code == 200
    assert c_resp.json()["message"] == "Deployment cancelled"

    # 2. Unsafe cancel in installing state
    job2 = DeploymentJob(
        device_id=test_esp32_device.id,
        release_id=rel.id,
        state="installing",
        target_version="1.2.0",
        requested_by=admin_user.id,
    )
    db_session.add(job2)
    await db_session.commit()

    unsafe_resp = await client.post(
        f"/api/deployments/{job2.id}/cancel",
        json={"reason": "Attempting abort during flash"},
        headers=operator_headers,
    )
    assert unsafe_resp.status_code == 409


@pytest.mark.asyncio
async def test_deployment_state_transitions_persist_and_rollout_cancel(
    db_session: AsyncSession, test_esp32_device, test_uno_device, admin_user
):
    """Regression test: progress_details, completed_at, verification_evidence, and lowercase rollout cancel."""
    from app.services.deployment_service import deployment_service

    rel = FirmwareRelease(
        version="2.1.0",
        mcu_family="esp32",
        target_boards=["esp32-wroom-32"],
        file_path="./test_rel.bin",
        file_size=2048,
        sha256="3333333333333333333333333333333333333333333333333333333333333333",
        is_approved=True,
        created_by=admin_user.id,
    )
    db_session.add(rel)
    await db_session.commit()

    job = DeploymentJob(
        device_id=test_esp32_device.id,
        release_id=rel.id,
        rollout_id="rollout-test-1",
        state="queued",
        target_version="2.1.0",
        requested_by=admin_user.id,
    )
    sibling = DeploymentJob(
        device_id=test_uno_device.id,
        release_id=rel.id,
        rollout_id="rollout-test-1",
        state="queued",
        target_version="2.1.0",
        requested_by=admin_user.id,
    )
    db_session.add_all([job, sibling])
    await db_session.commit()

    await deployment_service.transition_state(db_session, job, "PREFLIGHT", {"stage": "preflight"})
    await deployment_service.transition_state(db_session, job, "TRANSFERRING", {"bytes": 512})
    await deployment_service.transition_state(db_session, job, "INSTALLING", {"partition": "ota_1"})
    await deployment_service.transition_state(db_session, job, "REBOOTING", {"detail": "restarting"})
    await deployment_service.transition_state(db_session, job, "HEALTH_CHECK", {"detail": "verifying"})
    await deployment_service.transition_state(
        db_session,
        job,
        "SUCCESS",
        {"final_version": "2.1.0", "verification_evidence": {"sha256": rel.sha256}},
    )
    assert job.state == "success"
    assert job.completed_at is not None
    assert job.progress_details["bytes"] == 512
    assert job.progress_details["final_version"] == "2.1.0"
    assert job.verification_evidence == {"sha256": rel.sha256}

    # Verify cancel_remaining_rollout cancels lowercase 'queued' sibling jobs
    await deployment_service.cancel_remaining_rollout(db_session, "rollout-test-1", job.id)
    await db_session.refresh(sibling)
    assert sibling.state == "cancelled"
    assert sibling.completed_at is not None


@pytest.mark.asyncio
async def test_reconcile_stale_jobs_unblocks_queue_and_spa_fallback(
    client: AsyncClient, db_session: AsyncSession, test_esp32_device, admin_user
):
    """Verify interrupted active deployments reconcile cleanly on startup and SPA fallback preserves API 404s."""
    from app.services.deployment_service import deployment_service

    rel = FirmwareRelease(
        version="2.2.0",
        mcu_family="esp32",
        target_boards=["esp32-wroom-32"],
        file_path="./test_rel_22.bin",
        file_size=1024,
        sha256="4444444444444444444444444444444444444444444444444444444444444444",
        is_approved=True,
        created_by=admin_user.id,
    )
    db_session.add(rel)
    await db_session.commit()

    stale_job = DeploymentJob(
        device_id=test_esp32_device.id,
        release_id=rel.id,
        state="installing",
        target_version="2.2.0",
        requested_by=admin_user.id,
    )
    queued_job = DeploymentJob(
        device_id=test_esp32_device.id,
        release_id=rel.id,
        state="queued",
        target_version="2.2.0",
        requested_by=admin_user.id,
    )
    db_session.add_all([stale_job, queued_job])
    await db_session.commit()

    reconciled = await deployment_service.reconcile_stale_jobs()
    assert reconciled == 1

    await db_session.refresh(stale_job)
    await db_session.refresh(queued_job)
    assert stale_job.state == "failed"
    assert "restarted" in (stale_job.failure_reason or "").lower() or "restart" in (stale_job.failure_reason or "").lower()
    assert queued_job.state == "queued"

    # Verify /api/* 404 stays JSON and SPA route serves HTML when frontend/dist exists
    api_404 = await client.get("/api/nonexistent-endpoint")
    assert api_404.status_code == 404
    assert api_404.json()["detail"] == "Not Found"

    spa_resp = await client.get("/devices")
    assert spa_resp.status_code == 200
    assert "text/html" in spa_resp.headers.get("content-type", "")
