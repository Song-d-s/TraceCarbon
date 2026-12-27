from __future__ import annotations

import hashlib
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from tracecarbon.schemas import (
    EvidenceClass,
    MeasurementMethod,
    MeasurementObservation,
    MeasurementType,
    QualityAssessment,
    QualityGrade,
    RawReference,
    ResourceIdentity,
    SpanRecord,
)
from tracecarbon.storage import Database

T0 = datetime(2026, 3, 1, 12, 0, 0, tzinfo=UTC)


@pytest.fixture
def t0() -> datetime:
    return T0


@pytest.fixture
def make_target() -> Callable[..., ResourceIdentity]:
    def _make(**kwargs: Any) -> ResourceIdentity:
        base: dict[str, Any] = {
            "container_id": "c1",
            "container_name": "app",
            "host_name": "h1",
            "service_name": "svc",
        }
        base.update(kwargs)
        return ResourceIdentity(**{k: v for k, v in base.items() if v is not None})

    return _make


@pytest.fixture
def make_observation(t0: datetime) -> Callable[..., MeasurementObservation]:
    def _make(
        *,
        value: float = 120.0,
        unit: str = "J",
        mtype: MeasurementType = MeasurementType.energy,
        start: datetime | None = None,
        end: datetime | None = None,
        target: ResourceIdentity | None = None,
        source: str = "test.source",
        method: MeasurementMethod = MeasurementMethod.measured_hardware_counter,
        direct: bool = True,
        evidence_class: EvidenceClass | None = None,
        grade: QualityGrade = QualityGrade.medium,
        warnings: list[str] | None = None,
    ) -> MeasurementObservation:
        target = target or ResourceIdentity(container_id="c1", container_name="app", host_name="h1")
        start = start or t0
        end = end or start + timedelta(seconds=60)
        return MeasurementObservation(
            source=source,
            adapter="test",
            measurement_type=mtype,
            value=value,
            unit=unit,
            target=target,
            period_start=start,
            period_end=end,
            direct_measurement=direct,
            method=method,
            evidence_class=evidence_class,
            collection_method="unit test fixture",
            quality=QualityAssessment(grade=grade, warnings=warnings or []),
            raw_reference=RawReference(row=1),
        )

    return _make


@pytest.fixture
def make_span(t0: datetime) -> Callable[..., SpanRecord]:
    def _make(
        *,
        span_id: str = "s1",
        trace_id: str = "t1",
        name: str = "op",
        start: datetime | None = None,
        end: datetime | None = None,
        service: str = "svc",
        resource: ResourceIdentity | None = None,
        parent_span_id: str | None = None,
        kind: str = "SPAN_KIND_SERVER",
        status_code: str = "STATUS_CODE_UNSET",
        attributes: dict[str, Any] | None = None,
    ) -> SpanRecord:
        start = start or t0
        end = end if end is not None else start + timedelta(seconds=10)
        res = resource or ResourceIdentity(
            container_id="c1", container_name="app", host_name="h1", service_name=service
        )
        if res.service_name is None:
            res = res.model_copy(update={"service_name": service})
        return SpanRecord(
            trace_id=trace_id,
            span_id=span_id,
            parent_span_id=parent_span_id,
            name=name,
            kind=kind,
            service_name=service,
            start_time=start,
            end_time=end,
            duration_ms=(end - start).total_seconds() * 1000.0,
            status_code=status_code,
            attributes=attributes or {},
            resource_attributes={"service.name": service},
            resource=res,
        )

    return _make


@pytest.fixture
def db(tmp_path: Path) -> Database:
    database = Database(tmp_path / "test.db")
    database.migrate()
    yield database
    database.close()


@pytest.fixture
def client(tmp_path: Path):
    from fastapi.testclient import TestClient

    from tracecarbon.api import create_app

    app = create_app(str(tmp_path / "api.db"))
    with TestClient(app) as c:
        yield c


@pytest.fixture
def seeded_client(tmp_path: Path):
    from fastapi.testclient import TestClient

    from tracecarbon.api import create_app
    from tracecarbon.demo import seed_demo
    from tracecarbon.storage import Database

    db_path = tmp_path / "seeded.db"
    database = Database(db_path)
    database.migrate()
    seed_demo(database, now=datetime(2026, 3, 1, 12, 0, 0, tzinfo=UTC), windows=3, window_minutes=2)
    database.close()
    app = create_app(str(db_path))
    with TestClient(app) as c:
        yield c


def sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
