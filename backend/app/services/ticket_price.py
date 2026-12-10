from __future__ import annotations

import re

from app.models.poi import UNVERIFIED

_CLAUSE_SPLIT = re.compile(r"[。；;，,、\n]")
_PRICE = re.compile(r"(\d+(?:\.\d+)?)\s*元")

# 价格所在分句出现这些词，说明不是标准成人门票：折扣票、年票、附加服务。
_NON_ADMISSION = (
    "半票",
    "半价",
    "学生",
    "优待",
    "优惠",
    "儿童",
    "老人",
    "年票",
    "年卡",
    "特展",
    "观光车",
    "讲解",
    "扶梯",
    "索道",
    "游船",
    "电瓶车",
)
_FREE = ("免费", "免票", "免收")
# 免票写明适用人群时不算整体免费，否则「老人免票」会被当成门票 0 元。
_DISCOUNT_GROUP = (
    "周岁",
    "老人",
    "儿童",
    "学生",
    "军人",
    "残疾",
    "记者",
    "导游",
    "教师",
    "医护",
    "警察",
    "优待证",
    "残疾证",
    "导游证",
)


def parse_ticket_price(text: str) -> float | None:
    """从景点库票价原文里取标准成人门票价，解析不出唯一金额时返回 None。

    原文里多档票价是常态（成人/学生/年票/特展），旧实现把全部数字拼成一个数，
    熊猫基地会算出 8 位数票价。这里只在能唯一确定时返回金额，其余一律不编。
    """
    if not text or UNVERIFIED in text:
        return None

    admission: list[float] = []
    any_price = False
    general_free = False

    for clause in _CLAUSE_SPLIT.split(text):
        amounts = [float(match) for match in _PRICE.findall(clause)]
        if amounts:
            any_price = True
            if not any(word in clause for word in _NON_ADMISSION):
                admission.extend(amounts)
        elif any(word in clause for word in _FREE) and not any(
            word in clause for word in _DISCOUNT_GROUP
        ):
            general_free = True

    if general_free:
        # 整体免费但另有收费项目（特展、节庆）时，取 0 会少算、取票价会多算。
        return 0.0 if not any_price else None

    distinct = set(admission)
    if len(distinct) == 1:
        return distinct.pop()
    return None
