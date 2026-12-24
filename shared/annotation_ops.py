"""逐筆寫入標註（ADR-072）。

閱讀器過去把「自己手上的整份標註」寫回伺服器，伺服器不檢查這期間有沒有別人寫過，
所以兩台裝置輪流劃線時，後寫的會把先寫的蓋掉。這裡改成收「操作」：新增一筆、
修改一筆，套用在檔案當下的內容上。

這個模組只有純函式與資料形狀；讀檔、上鎖、寫檔在
:meth:`shared.annotation_store.AnnotationStore.mutate`。

識別（ADR-072 D2）：項目沒有 id，用「建立時間＋位置」。位置是 ``cfi``，沒有時用
``cfi_anchor``、``chapter_ref``（反思）。把螢光加上文字變成註解時這兩者都不變，
所以 type 不算在識別裡。
"""

from __future__ import annotations

from typing import Annotated, Literal, Union

from pydantic import BaseModel, ConfigDict, Field

from shared.schemas.annotations import AnnotationItemV3, AnnotationSetV3

# 一次請求最多幾筆。離線一整個星期的劃線也到不了這個數；上限只是不讓一個壞掉的
# 客戶端一次塞進無限長的清單。
MAX_OPS_PER_REQUEST = 1000

OpStatus = Literal["applied", "duplicate", "conflict", "missing", "ambiguous"]


class AddOp(BaseModel):
    model_config = ConfigDict(extra="forbid")
    op: Literal["add"]
    item: AnnotationItemV3


class EditOp(BaseModel):
    """把一筆既有項目換成 ``item``。``item`` 的建立時間與位置必須與原本那筆相同。

    ``base_modified_at`` 是送出這個修改的裝置當初看到的 ``modified_at``。伺服器上那
    一筆的 ``modified_at`` 不同，代表它在別處被改過（ADR-072 D4）。
    """

    model_config = ConfigDict(extra="forbid")
    op: Literal["edit"]
    base_modified_at: str
    item: AnnotationItemV3


AnnotationOp = Annotated[Union[AddOp, EditOp], Field(discriminator="op")]


class AnnotationOpsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ops: list[AnnotationOp] = Field(min_length=1, max_length=MAX_OPS_PER_REQUEST)


class OpResult(BaseModel):
    """一筆操作的結果。

    - ``applied``：套用了。
    - ``duplicate``：檔案裡已經是這個樣子（同一筆操作重送）。客戶端當作完成。
    - ``conflict``：要改的那一筆在別處被改過，沒有套用；``current`` 是伺服器上的版本。
    - ``missing``：要改的那一筆不在了，沒有套用。
    - ``ambiguous``：檔案裡有兩筆以上對得上同一個識別，沒有套用。
    """

    status: OpStatus
    current: dict | None = None


def item_key(item: AnnotationItemV3) -> tuple[str, str]:
    anchor = (
        getattr(item, "cfi", None)
        or getattr(item, "cfi_anchor", None)
        or getattr(item, "chapter_ref", None)
        or ""
    )
    return (item.created_at, anchor)


def apply_ops(ann_set: AnnotationSetV3, ops: list[AddOp | EditOp]) -> tuple[list[OpResult], bool]:
    """把 ``ops`` 依序套用到 ``ann_set``（就地修改 ``items``）。

    回傳每筆的結果，以及集合有沒有變。一筆沒套用不影響其他筆。
    """
    results: list[OpResult] = []
    changed = False
    for op in ops:
        key = item_key(op.item)
        matches = [i for i, existing in enumerate(ann_set.items) if item_key(existing) == key]

        if isinstance(op, AddOp):
            if matches:
                results.append(OpResult(status="duplicate"))
            else:
                ann_set.items.append(op.item)
                changed = True
                results.append(OpResult(status="applied"))
            continue

        if not matches:
            results.append(OpResult(status="missing"))
        elif len(matches) > 1:
            results.append(OpResult(status="ambiguous"))
        else:
            index = matches[0]
            existing = ann_set.items[index]
            if existing == op.item:
                results.append(OpResult(status="duplicate"))
            elif existing.modified_at == op.base_modified_at:
                ann_set.items[index] = op.item
                changed = True
                results.append(OpResult(status="applied"))
            else:
                results.append(OpResult(status="conflict", current=existing.model_dump()))
    return results, changed
