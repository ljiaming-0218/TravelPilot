from __future__ import annotations

from app.services.ticket_price import parse_ticket_price

# 下面 9 条是 backend/data/chengdu_poi.json 里的真实票价原文，不是造的样例。
PANDA = (
    "成人票 55 元/人；学生票 27 元/人（本科及以下在读）；单人年票 168 元/年。"
    "60 周岁及以上老人、6 周岁或 1.3 米以下儿童免票且免预约；现役/退役军人、残疾人等免费不免票。观光车另计"
)
DUFU = (
    "全票 50 元/人·次，半票 25 元/人·次（全日制本科及以下学生），年票 100 元/人/年。"
    "60 周岁及以上、18 周岁（不含）以下、残疾人、现役军人等免费"
)
WUHOU = (
    "全价票 50 元/人次，半价票 25 元/人次（18—23 周岁全日制本科及以下在校学生），年票 100 元/人/年。"
    "60 周岁及以上、18 周岁（不含）以下、残疾人、现役军人等免费"
)
DUJIANGYAN = (
    "成人票 80 元/人；学生票 40 元/人（6 周岁-18 周岁或全日制本科以下学生）。"
    "6 周岁（含）以下或 1.3 米（含）以下儿童、65 周岁（含）以上老人、残疾人、现役军人、记者、导游等免票。"
    "门票不含观光车、步雲廊扶梯、讲解服务"
)
QINGYANG = (
    "成人票 10 元/张；学生票 5 元/张（需学生证或学信网证明）。"
    "免票：1.2 米以下儿童、60 周岁及以上老人、现役及退役军人（凭优待证）、持残疾证残障人士、持导游证导游"
)
PEOPLES_PARK = "免费（官网《游园须知》列明辛亥秋保路死事纪念碑与四川保路运动史事陈列馆免费参观；公园未列门票）"
WENSHU = "免费（官网《寺院简介》：全年免收门票、免费文明进香）"
CHENGDU_MUSEUM = (
    "常设展免费预约入馆；2026-04-30 至 2026-08-23 特展《钢铁与荣耀：意大利都灵王宫博物馆藏骑士文物展》"
    "单人票 50 元/人、优待票 25 元/人（持特展票无须重复预约入馆凭证）"
)
JINLI = (
    "免费。重大节庆期间街区并入活动范围并收费：2026 武侯祠成都大庙会（2026-02-13 至 03-03）"
    "全价 40 元、半价 20 元，每日 21:30 起锦里街区对外免费开放"
)


# --- 真实票价原文 -----------------------------------------------------------


def test_adult_price_is_taken_from_labeled_clause() -> None:
    assert parse_ticket_price(PANDA) == 55.0
    assert parse_ticket_price(DUFU) == 50.0
    assert parse_ticket_price(WUHOU) == 50.0
    assert parse_ticket_price(DUJIANGYAN) == 80.0
    assert parse_ticket_price(QINGYANG) == 10.0


def test_multi_tier_text_never_concatenates_every_number() -> None:
    """回归：旧实现把所有数字拼成一个数，熊猫基地会算出 8 位数票价。"""
    assert parse_ticket_price(PANDA) is not None
    assert parse_ticket_price(PANDA) < 1000


def test_free_admission_without_any_price_is_zero() -> None:
    assert parse_ticket_price(PEOPLES_PARK) == 0.0
    assert parse_ticket_price(WENSHU) == 0.0


def test_free_admission_with_paid_addon_is_not_decidable() -> None:
    """常设展免费但特展收费、街区免费但庙会收费：取 0 会少算，取票价会多算，一律不编。"""
    assert parse_ticket_price(CHENGDU_MUSEUM) is None
    assert parse_ticket_price(JINLI) is None


def test_unverified_text_is_none() -> None:
    assert parse_ticket_price("未获取") is None


# --- 边界 -------------------------------------------------------------------


def test_single_unlabeled_price_is_accepted() -> None:
    assert parse_ticket_price("50 元") == 50.0


def test_discount_only_price_is_not_adult_price() -> None:
    assert parse_ticket_price("学生票 27 元/人") is None


def test_annual_pass_is_not_admission_price() -> None:
    assert parse_ticket_price("年票 100 元/人/年") is None


def test_addon_price_is_not_admission_price() -> None:
    assert parse_ticket_price("观光车 20 元") is None


def test_two_different_adult_prices_are_ambiguous() -> None:
    assert parse_ticket_price("成人票 50 元/人；成人票 60 元/人") is None


def test_number_without_yuan_is_not_a_price() -> None:
    assert parse_ticket_price("门票 50") is None


def test_decimal_price_is_kept() -> None:
    assert parse_ticket_price("成人票 55.5 元/人") == 55.5


def test_empty_text_is_none() -> None:
    assert parse_ticket_price("") is None
