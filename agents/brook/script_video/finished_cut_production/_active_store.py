"""Atomic episode-level Active Asset Store writer and resolver."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Mapping

from ._assets import (
    AssetContractError,
    AssetKind,
    AssetRecord,
    CompactAssetReceipt,
    ResolvedAsset,
    WorkerCatalogItem,
    WorkerSelectionCatalog,
)
from ._digest import file_digest as _file_digest

_INDEX_SCHEMA = "nakama.finished-cut-active-assets.v1"
_NEUTRAL_KINDS = frozenset({AssetKind.STOCK, AssetKind.PHOTO, AssetKind.NON_EDITORIAL_CLIP})
_INDEX_KEYS = {"schema", "payload_sha256", "payload"}
_INDEX_PAYLOAD_KEYS = {"episode_id", "records"}
_RECORD_KEYS = {
    "digest",
    "extension",
    "kind",
    "visual_summary",
    "width",
    "height",
    "duration_sec",
    "recipe_identity",
    "compact_receipt",
}

#: ADR-069 之前每一筆紀錄都存著 `release_ids`（「哪個已封存的 Release 用了這份
#: 素材」）。實測 322 筆沒有一筆非空——`bind_release` 在生產線上從未被呼叫過，
#: 而它要回答的那個問題隨封存鏈一起退役了。既有 index 照樣讀得回來，下一次
#: publish 重寫整份時這個鍵就會消失。
_LEGACY_RECORD_KEYS = {"release_ids"}


class ActiveAssetStoreError(AssetContractError):
    """The Active Asset Store cannot prove an exact content or index identity."""


@dataclass(frozen=True, slots=True)
class ActiveAssetPublication:
    source_path: Path
    kind: AssetKind
    visual_summary: str | None = None
    width: int | None = None
    height: int | None = None
    duration_sec: float | None = None
    recipe_identity: str | None = None
    compact_receipt: CompactAssetReceipt | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "source_path", Path(self.source_path))


def _video_start_sec(path: Path) -> float:
    """影片第一格在第幾秒。不是影片、或讀不出來就回 0——能不能播由後面的驗證管。"""
    executable = shutil.which("ffprobe")
    if executable is None or path.suffix.lower() not in {".mov", ".mp4"}:
        return 0.0
    argv = [executable, "-v", "error", "-select_streams", "v:0"]
    argv += ["-show_entries", "stream=start_time", "-of", "csv=p=0", str(path)]
    probe = subprocess.run(argv, capture_output=True, text=True, errors="replace", check=False)
    try:
        return float(probe.stdout.strip().strip(","))
    except ValueError:
        return 0.0


class ActiveAssetStore:
    """Hide content publication, atomic indexing and exact resolution behind one Interface."""

    def __init__(
        self,
        *,
        root: Path,
        episode_id: str,
        records: tuple[AssetRecord, ...],
    ) -> None:
        self._root = root
        self._episode_id = episode_id
        self._records = records
        self._verified_signatures: dict[str, tuple[int, int]] = {}
        self._reindex()

    @classmethod
    def open(cls, root: str | Path, *, episode_id: str) -> ActiveAssetStore:
        if not isinstance(episode_id, str) or not episode_id.strip():
            raise ActiveAssetStoreError("Active Asset Store episode identity is empty")
        resolved_root = Path(root).resolve()
        records = _read_index(resolved_root / "index.v1.json", episode_id=episode_id)
        return cls(root=resolved_root, episode_id=episode_id, records=records)

    def publish(self, publication: ActiveAssetPublication) -> ResolvedAsset:
        source = publication.source_path.resolve(strict=True)
        if not source.is_file():
            raise ActiveAssetStoreError("asset publication source is not a regular file")
        extension = source.suffix.lower()
        digest = _file_digest(source)
        try:
            media_bytes = source.stat().st_size
        except OSError as exc:
            raise ActiveAssetStoreError("asset publication source is unreadable") from exc
        if publication.kind in _NEUTRAL_KINDS:
            # 素材從第 0 格放上時間軸；畫面晚一格才開始，成片開頭就閃一格黑
            # （洪元建長精華，2027-01-03：三支 stock 都是手寫 ffmpeg 先轉格率裁壞的）。
            offset = _video_start_sec(source)
            if offset > 0.001:
                raise ActiveAssetStoreError(
                    f"{source.name} 的畫面從 {offset:.3f} 秒才開始，放上時間軸開頭會是黑的；"
                    "請用 scripts/add_longform_stock.py 從原片重裁"
                )
            # 收據是**紀錄**，不是門。修修 2026-09-13：「我從來沒有要求要做這件事情
            # ……我要的東西很簡單，就是很順暢地將一集節目推進到我要的結果。」
            #
            # 追這條規則的來歷：2026-08-26 `3905fc2c`（commit body 是空的）第一次
            # 造出 acquisition receipt，2026-08-29 ADR-066 的 authority 核心把它變成
            # publish 時的硬擋。沒有任何一次 owner 要求過。而它實際擋掉的是什麼——
            # #1245 就是活生生的例子：Envato 併站之後，這道門讓當天買的素材登錄不
            # 進來，除非偽造網址或把授權素材謊報成別的 source_class。
            #
            # 所以：有收據就照驗（`CompactAssetReceipt.__post_init__` 那一整圈照跑，
            # 而且 sha256 必須對得上實際 bytes——那才是真的在保護來歷）；沒有收據就
            # 存 None，照樣上片。
            compact_receipt = publication.compact_receipt
            if compact_receipt is not None:
                if compact_receipt.origin != "neutral_acquisition":
                    raise ActiveAssetStoreError(
                        "neutral asset provenance must describe an acquisition"
                    )
                if (
                    compact_receipt.media_sha256 != digest
                    or compact_receipt.media_bytes != media_bytes
                ):
                    raise ActiveAssetStoreError(
                        "neutral acquisition provenance differs from source content"
                    )
        else:
            if publication.compact_receipt is not None:
                raise ActiveAssetStoreError(
                    "generated asset provenance is minted by the Active Asset Store"
                )
            compact_receipt = CompactAssetReceipt(
                origin="current_generated",
                media_sha256=digest,
                media_bytes=media_bytes,
            )
        record = AssetRecord(
            digest=digest,
            extension=extension,
            kind=publication.kind,
            visual_summary=publication.visual_summary,
            width=publication.width,
            height=publication.height,
            duration_sec=publication.duration_sec,
            recipe_identity=publication.recipe_identity,
            compact_receipt=compact_receipt,
        )
        prior = self._by_digest.get(digest)
        if prior is not None:
            # 同一份 bytes 只能有一筆 record（content-addressed）。若新舊只差在
            # `recipe_identity`，那不是衝突：兩個配方算出同一個畫面，本來就該共用
            # 這份媒體。recipe identity 是快取鍵，不是內容的一部分。
            #
            # 舊 store 裡有一批 record 是用「含 run_id/event_id」的舊式 identity 發布的
            # （見 `_engine._derived_asset_request` 的註解），重跑時算出的新 identity
            # 對不上、重 render 又撞上同一個 digest。這裡不放行的話，那些集數永遠
            # 建置不過去，而且錯誤訊息完全看不出原因。
            if (
                record.recipe_identity is not None
                and prior.recipe_identity is not None
                and record.recipe_identity != prior.recipe_identity
                and replace(record, recipe_identity=prior.recipe_identity) == prior
            ):
                return self._resolve_record(prior)
            if prior != record:
                raise ActiveAssetStoreError("content digest already has conflicting asset metadata")
            return self._resolve_record(prior)
        if record.recipe_identity is not None and record.recipe_identity in self._by_recipe:
            raise ActiveAssetStoreError("recipe identity already resolves to different content")

        target = self._object_path(record)
        _publish_object(source, target, expected_digest=digest)
        updated = (*self._records, record)
        _write_index(
            self._root / "index.v1.json",
            episode_id=self._episode_id,
            records=updated,
        )
        self._records = updated
        self._reindex()
        return self._resolve_record(record)

    @property
    def episode_id(self) -> str:
        return self._episode_id

    def resolve_exact_recipe(self, recipe_identity: str) -> ResolvedAsset:
        try:
            record = self._by_recipe[recipe_identity]
        except KeyError as exc:
            raise ActiveAssetStoreError(
                "no asset matches the exact current recipe identity"
            ) from exc
        return self._resolve_record(record)

    def find_exact_recipe(self, recipe_identity: str) -> ResolvedAsset | None:
        record = self._by_recipe.get(recipe_identity)
        if record is None:
            return None
        return self._resolve_record(record)

    def worker_selection_catalog(self) -> WorkerSelectionCatalog:
        return WorkerSelectionCatalog(
            WorkerCatalogItem(
                reference=record.reference,
                kind=record.kind,
                visual_summary=record.visual_summary,
                width=record.width,
                height=record.height,
                duration_sec=record.duration_sec,
            )
            for record in self._records
            if record.kind in _NEUTRAL_KINDS
        )

    def resolve_worker_asset(self, reference: str) -> ResolvedAsset:
        self.worker_selection_catalog().resolve_dp_reference(reference)
        return self._resolve_record(self._record_for_reference(reference))

    def resolve_active_asset(self, reference: str) -> ResolvedAsset:
        return self._resolve_record(self._record_for_reference(reference))

    def _replace_record(self, prior: AssetRecord, updated_record: AssetRecord) -> AssetRecord:
        updated = tuple(
            updated_record if item.digest == prior.digest else item for item in self._records
        )
        _write_index(
            self._root / "index.v1.json",
            episode_id=self._episode_id,
            records=updated,
        )
        self._records = updated
        self._reindex()
        return updated_record

    def _reindex(self) -> None:
        # 少一張收據不再是索引壞掉——見 `publish` 的註解。
        if len({record.digest for record in self._records}) != len(self._records):
            raise ActiveAssetStoreError("Active Asset Store index has duplicate content identity")
        recipe_ids = tuple(
            record.recipe_identity for record in self._records if record.recipe_identity is not None
        )
        if len(set(recipe_ids)) != len(recipe_ids):
            raise ActiveAssetStoreError("Active Asset Store index has duplicate recipe identity")
        self._by_digest = {record.digest: record for record in self._records}
        self._by_reference = {record.reference: record for record in self._records}
        self._by_recipe = {
            record.recipe_identity: record
            for record in self._records
            if record.recipe_identity is not None
        }

    def _record_for_reference(self, reference: str) -> AssetRecord:
        try:
            return self._by_reference[reference]
        except KeyError as exc:
            raise ActiveAssetStoreError("asset reference is not in the Active Asset Store") from exc

    def _object_path(self, record: AssetRecord) -> Path:
        return self._root / "sha256" / record.digest[:2] / f"{record.digest}{record.extension}"

    def _resolve_record(self, record: AssetRecord) -> ResolvedAsset:
        path = self._object_path(record)
        try:
            resolved = path.resolve(strict=True)
            resolved.relative_to(self._root)
        except (FileNotFoundError, ValueError) as exc:
            raise ActiveAssetStoreError(
                "active asset object is missing or outside its store"
            ) from exc
        if not resolved.is_file():
            raise ActiveAssetStoreError("active asset object content is corrupt")
        try:
            stat = resolved.stat()
        except OSError as exc:
            raise ActiveAssetStoreError("active asset object is unreadable") from exc
        signature = (stat.st_size, stat.st_mtime_ns)
        if self._verified_signatures.get(record.digest) != signature:
            if _file_digest(resolved) != record.digest:
                raise ActiveAssetStoreError("active asset object content is corrupt")
            self._verified_signatures[record.digest] = signature
        return ResolvedAsset(record=record, path=resolved)


def _publish_object(source: Path, target: Path, *, expected_digest: str) -> None:
    if target.exists():
        if not target.is_file() or _file_digest(target) != expected_digest:
            raise ActiveAssetStoreError("content-addressed target is corrupt")
        return
    staging = target.with_name(f".{target.name}.staging")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with source.open("rb") as reader, staging.open("xb") as writer:
            shutil.copyfileobj(reader, writer, length=1024 * 1024)
            writer.flush()
            os.fsync(writer.fileno())
        if _file_digest(staging) != expected_digest:
            raise ActiveAssetStoreError("staged asset digest differs from source")
        os.replace(staging, target)
    except OSError as exc:
        raise ActiveAssetStoreError("atomic asset publication failed") from exc


def _read_index(path: Path, *, episode_id: str) -> tuple[AssetRecord, ...]:
    staging = _staging_path(path)
    if staging.exists():
        raise ActiveAssetStoreError("incomplete Active Asset Store index exists")
    if not path.exists():
        return ()
    try:
        envelope = json.loads(path.read_bytes())
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ActiveAssetStoreError("Active Asset Store index is unreadable") from exc
    if (
        not isinstance(envelope, dict)
        or set(envelope) != _INDEX_KEYS
        or envelope.get("schema") != _INDEX_SCHEMA
    ):
        raise ActiveAssetStoreError("Active Asset Store index schema is invalid")
    payload = envelope.get("payload")
    if not isinstance(payload, dict) or set(payload) != _INDEX_PAYLOAD_KEYS:
        raise ActiveAssetStoreError("Active Asset Store index payload is invalid")
    digest = envelope.get("payload_sha256")
    if digest != hashlib.sha256(_canonical_json(payload)).hexdigest():
        raise ActiveAssetStoreError("Active Asset Store index checksum differs")
    if payload.get("episode_id") != episode_id:
        raise ActiveAssetStoreError("Active Asset Store index belongs to another episode")
    rows = payload.get("records")
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ActiveAssetStoreError("Active Asset Store records are invalid")
    if any(set(row) - _LEGACY_RECORD_KEYS != _RECORD_KEYS for row in rows):
        raise ActiveAssetStoreError("Active Asset Store record fields are invalid")
    try:
        return tuple(
            AssetRecord(
                digest=_required_string(row, "digest"),
                extension=_required_string(row, "extension"),
                kind=AssetKind(_required_string(row, "kind")),
                visual_summary=_optional_string(row, "visual_summary"),
                width=_optional_integer(row, "width"),
                height=_optional_integer(row, "height"),
                duration_sec=_optional_number(row, "duration_sec"),
                recipe_identity=_optional_string(row, "recipe_identity"),
                compact_receipt=_compact_receipt_from_dict(row.get("compact_receipt")),
            )
            for row in rows
        )
    except (ValueError, TypeError) as exc:
        raise ActiveAssetStoreError("Active Asset Store record is invalid") from exc


def _write_index(path: Path, *, episode_id: str, records: tuple[AssetRecord, ...]) -> None:
    payload: dict[str, Any] = {
        "episode_id": episode_id,
        "records": [
            {
                "digest": record.digest,
                "extension": record.extension,
                "kind": record.kind.value,
                "visual_summary": record.visual_summary,
                "width": record.width,
                "height": record.height,
                "duration_sec": record.duration_sec,
                "recipe_identity": record.recipe_identity,
                "compact_receipt": _compact_receipt_to_dict(record.compact_receipt),
            }
            for record in records
        ],
    }
    envelope = {
        "schema": _INDEX_SCHEMA,
        "payload_sha256": hashlib.sha256(_canonical_json(payload)).hexdigest(),
        "payload": payload,
    }
    encoded = _canonical_json(envelope) + b"\n"
    staging = _staging_path(path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with staging.open("xb") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(staging, path)
    except OSError as exc:
        raise ActiveAssetStoreError("atomic Active Asset Store index write failed") from exc


def _staging_path(path: Path) -> Path:
    return path.with_name(f".{path.name}.staging")


def _canonical_json(value: Mapping[str, Any]) -> bytes:
    try:
        return json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ActiveAssetStoreError("Active Asset Store index is not canonical JSON") from exc


def _required_string(payload: Mapping[str, Any], key: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value:
        raise ActiveAssetStoreError(f"Active Asset Store field is not a string: {key}")
    return value


def _optional_string(payload: Mapping[str, Any], key: str) -> str | None:
    value = payload.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or not value:
        raise ActiveAssetStoreError(f"Active Asset Store field is not optional text: {key}")
    return value


def _string_list(payload: Mapping[str, Any], key: str) -> tuple[str, ...]:
    value = payload.get(key)
    if not isinstance(value, list) or any(not isinstance(item, str) or not item for item in value):
        raise ActiveAssetStoreError(f"Active Asset Store field is not a string list: {key}")
    return tuple(value)


def _optional_integer(payload: Mapping[str, Any], key: str) -> int | None:
    value = payload.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ActiveAssetStoreError(f"Active Asset Store field is not an optional integer: {key}")
    return value


def _optional_number(payload: Mapping[str, Any], key: str) -> float | None:
    value = payload.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ActiveAssetStoreError(f"Active Asset Store field is not optional numeric: {key}")
    return float(value)


def _compact_receipt_to_dict(receipt: CompactAssetReceipt | None) -> dict[str, object] | None:
    if receipt is None:
        return None
    result: dict[str, object] = {
        "origin": receipt.origin,
        "media_sha256": receipt.media_sha256,
        "media_bytes": receipt.media_bytes,
    }
    if receipt.origin == "neutral_acquisition":
        result.update(
            {
                "source_class": receipt.source_class,
                "provider": receipt.provider,
                "provider_item_id": receipt.provider_item_id,
                "source_url": receipt.source_url,
                "license": receipt.license,
                "acquired_at": receipt.acquired_at,
                "forensic_receipt_ref": receipt.forensic_receipt_ref,
            }
        )
    return result


def _compact_receipt_from_dict(value: object) -> CompactAssetReceipt | None:
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ActiveAssetStoreError("Active Asset Store compact receipt is invalid")
    origin = value.get("origin")
    common_keys = {"origin", "media_sha256", "media_bytes"}
    neutral_keys = common_keys | {
        "source_class",
        "provider",
        "provider_item_id",
        "source_url",
        "license",
        "acquired_at",
        "forensic_receipt_ref",
    }
    expected_keys = common_keys if origin == "current_generated" else neutral_keys
    if set(value) != expected_keys:
        raise ActiveAssetStoreError("Active Asset Store compact receipt fields are invalid")
    try:
        return CompactAssetReceipt(
            origin=origin,
            media_sha256=value["media_sha256"],
            media_bytes=value["media_bytes"],
            source_class=value.get("source_class"),
            provider=value.get("provider"),
            provider_item_id=value.get("provider_item_id"),
            source_url=value.get("source_url"),
            license=value.get("license"),
            acquired_at=value.get("acquired_at"),
            forensic_receipt_ref=value.get("forensic_receipt_ref"),
        )
    except (AssetContractError, KeyError, TypeError) as exc:
        raise ActiveAssetStoreError("Active Asset Store compact receipt is invalid") from exc
