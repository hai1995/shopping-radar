#!/usr/bin/env python3
"""购物捡漏雷达——线报抓取与筛选脚本。

职责：
1. 读取 config.json 中的公开 RSS / Atom 源；
2. 抓取并解析标题、链接、描述、发布时间；
3. 按「价格信号 + 购物信号」双重规则过滤、打分、去重；
4. 生成 data/deals.json（页面数据）与 data/history.json（已推送 id）；
5. 可选：通过 Secrets 注入的 PUSH_WEBHOOK 推送新发现。

合规说明：本脚本只做公开信息发现与提醒，不登录、不领券、不下单、不绕过任何风控。
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import os
import re
import sys
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime, parsedate_to_datetime
from pathlib import Path
from typing import Any
from urllib.parse import urljoin
from zoneinfo import ZoneInfo

try:
    import requests
except ImportError:  # 仅 --demo 模式允许没有 requests
    requests = None  # type: ignore[assignment]

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
DEFAULT_CONFIG = ROOT / "config.json"
TZ = ZoneInfo("Asia/Shanghai")

USER_AGENT = (
    "Mozilla/5.0 (compatible; ShoppingRadarBot/1.0; "
    "+https://github.com/hai1995/shopping-radar) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)

# 匹配任意 HTML 标签
TAG_RE = re.compile(r"<[^>]+>")
# 连续空白
SPACE_RE = re.compile(r"\s+")
# 标题中明确标注的成交价，如「【￥59.90】」「[¥9.9]」
BRACKET_PRICE_RE = re.compile(r"[【\[（(]\s*[¥￥]\s*(\d+(?:\.\d+)?)\s*[】\]）)]")

# 部分线报站会用「某宝 / 某猫」代称平台，展示时还原为常见名称
PLATFORM_ALIASES = {"某宝": "淘宝", "某猫": "天猫", "某东": "京东", "某多": "拼多多"}

# 价格解析规则：顺序不敏感，取全部命中值中的最小值
PRICE_PATTERNS: list[tuple[re.Pattern[str], Any]] = [
    # ¥9.9 / ￥199
    (re.compile(r"[¥￥]\s*(\d+(?:\.\d+)?)"), lambda m: float(m.group(1))),
    # 9.9元 / 199 元
    (re.compile(r"(\d+(?:\.\d+)?)\s*元"), lambda m: float(m.group(1))),
    # 9毛 → 0.9；排除「9块9毛」中的重复匹配，以及「9毛巾」这类词
    (re.compile(r"(?<!块)(?<![\d.])(\d+(?:\.\d+)?)\s*毛(?!巾)"), lambda m: float(m.group(1)) / 10),
    # 1分钱 → 0.01；注意必须有「钱」字，"18分" 不会被当成价格
    (re.compile(r"(\d+)\s*分钱"), lambda m: float(m.group(1)) / 100),
    # 9块9 → 9.9；9块9毛 → 9.9
    (re.compile(r"(\d+)\s*块\s*(\d)\s*(?:毛)?"), lambda m: int(m.group(1)) + int(m.group(2)) / 10),
    # 9块 → 9（后面不能再跟数字，避免重复匹配 9块9）
    (re.compile(r"(\d+(?:\.\d+)?)\s*块(?![\d.])"), lambda m: float(m.group(1))),
    # 9.9包邮
    (re.compile(r"(\d+(?:\.\d+)?)\s*包邮"), lambda m: float(m.group(1))),
]

DEMO_XML = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>购物捡漏雷达 · 内置样例</title>
    <link>https://example.com/demo</link>
    <description>用于离线验证页面渲染的样例线报</description>
    {items}
  </channel>
</rss>
"""


def log(message: str) -> None:
    """带时间戳的中文日志。"""
    print(f"[{datetime.now(TZ).strftime('%H:%M:%S')}] {message}", flush=True)


def now_iso() -> str:
    return datetime.now(TZ).isoformat(timespec="seconds")


def load_json(path: Path, default: Any) -> Any:
    """读取 JSON，文件缺失或损坏时返回默认值。"""
    try:
        with path.open("r", encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        return default
    except (json.JSONDecodeError, OSError) as exc:
        log(f"读取 {path} 失败，使用默认值：{exc}")
        return default


def write_json(path: Path, payload: Any) -> None:
    """以 UTF-8、缩进 2 的格式原子写入 JSON。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    tmp.replace(path)


def clean_text(raw: str | None, limit: int = 500) -> str:
    """去掉 HTML 标签、实体与多余空白。"""
    if not raw:
        return ""
    text = re.sub(r"<!\[CDATA\[(.*?)\]\]>", r"\1", raw, flags=re.S)
    text = TAG_RE.sub(" ", text)
    text = html.unescape(text)
    text = text.replace("\u3000", " ").replace("\xa0", " ")
    text = SPACE_RE.sub(" ", text).strip()
    return text[:limit]


def local_name(tag: str) -> str:
    """返回去掉命名空间后的标签名（小写）。"""
    return tag.rsplit("}", 1)[-1].lower()


def element_text(el: ET.Element) -> str:
    """拼接元素内全部文本，兼容 Atom 的 XHTML 内容。"""
    return "".join(el.itertext())


def child_text(el: ET.Element, names: set[str]) -> str:
    for child in el:
        if local_name(child.tag) in names:
            text = element_text(child).strip()
            if text:
                return text
    return ""


def parse_datetime(value: str) -> datetime | None:
    """解析 RFC 822（RSS）或 ISO 8601（Atom）时间。"""
    value = (value or "").strip()
    if not value:
        return None
    try:
        dt = parsedate_to_datetime(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(TZ)
    except (TypeError, ValueError, OverflowError):
        pass
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(TZ)
    except (TypeError, ValueError):
        return None


def parse_feed(xml_bytes: bytes, feed_url: str) -> list[dict[str, Any]]:
    """解析 RSS 2.0 / Atom，返回原始条目列表。"""
    root = ET.fromstring(xml_bytes)
    entries: list[dict[str, Any]] = []

    for node in root.iter():
        if local_name(node.tag) not in {"item", "entry"}:
            continue

        title = clean_text(child_text(node, {"title"}), 200)
        description = clean_text(
            child_text(node, {"description", "summary", "content", "encoded"}), 500
        )

        link = child_text(node, {"link"}).strip()
        if not link:
            for child in node:
                if local_name(child.tag) == "link" and child.get("href"):
                    rel = (child.get("rel") or "alternate").lower()
                    if rel in {"alternate", ""}:
                        link = (child.get("href") or "").strip()
                        break

        published_raw = child_text(node, {"pubdate", "published", "updated", "date"})
        published = parse_datetime(published_raw)

        if not title or not link:
            continue

        entries.append(
            {
                "title": title,
                "url": urljoin(feed_url, link),
                "description": description,
                "published": published,
            }
        )

    return entries


def extract_price(text: str) -> float | None:
    """解析文本中的到手价，取所有命中值中的最小值。

    支持：¥9.9、9.9元、9毛、1分钱、9块9、9块、9.9包邮。
    「分」必须紧跟「钱」才视为价格，避免把「18分领先」误判为 0.18 元。
    """
    values: list[float] = []
    for pattern, convert in PRICE_PATTERNS:
        for match in pattern.finditer(text):
            try:
                price = float(convert(match))
            except (TypeError, ValueError):
                continue
            if 0 <= price <= 100000:
                values.append(price)
    if not values:
        return None
    return round(min(values), 2)


def extract_deal_price(title: str, description: str) -> float | None:
    """提取「到手价」。

    线报网站的标题通常用「【￥59.90】」明确标注成交价，优先级最高；
    其次解析标题中的价格；最后才回退到描述，避免把「1 元礼金」
    「99.9%」这类描述里的数字误当成商品价格。
    """
    bracket_prices: list[float] = []
    for match in BRACKET_PRICE_RE.finditer(title):
        try:
            bracket_prices.append(float(match.group(1)))
        except (TypeError, ValueError):
            continue
    if bracket_prices:
        return round(min(bracket_prices), 2)

    title_price = extract_price(title)
    if title_price is not None:
        return title_price

    description_brackets: list[float] = []
    for match in BRACKET_PRICE_RE.finditer(description):
        try:
            description_brackets.append(float(match.group(1)))
        except (TypeError, ValueError):
            continue
    if description_brackets:
        return round(min(description_brackets), 2)

    return extract_price(description)


def make_id(title: str, url: str) -> str:
    """md5(title|url) 前 16 位，作为稳定去重 id。"""
    return hashlib.md5(f"{title}|{url}".encode("utf-8")).hexdigest()[:16]


def matched_words(text_lower: str, words: list[str]) -> list[str]:
    """返回文本中命中的关键词（忽略大小写，保序去重）。"""
    hits: list[str] = []
    for word in words:
        word = str(word).strip()
        if word and word.lower() in text_lower and word not in hits:
            hits.append(word)
    return hits


def evaluate(raw: dict[str, Any], config: dict[str, Any]) -> dict[str, Any] | None:
    """按「价格信号 + 购物信号」规则判断是否保留，并生成结构化条目。"""
    title = raw["title"]
    description = raw.get("description", "")
    text = f"{title} {description}"
    text_lower = text.lower()

    platform_words = [str(w) for w in config.get("platform_words", [])]
    price_words = [str(w) for w in config.get("price_words", [])]
    category_words = [str(w) for w in config.get("category_words", [])]
    exclude_words = [str(w) for w in config.get("exclude_words", [])]
    max_price = float(config.get("max_price_yuan", 9.9))

    # 1. 排除词优先：命中直接丢弃
    if matched_words(text_lower, exclude_words):
        return None

    # 2. 价格解析：解析价高于阈值直接丢弃（即使命中了便宜信号词）
    price = extract_deal_price(title, description)
    if price is not None and price > max_price:
        return None

    price_hits = matched_words(text_lower, price_words)
    platform_hits = matched_words(text_lower, platform_words)
    category_hits = matched_words(text_lower, category_words)

    # 3. 价格信号：命中任一价格词，或解析价 ≤ 阈值
    price_signal = bool(price_hits) or (price is not None and price <= max_price)
    # 4. 购物信号：命中平台词或品类词
    shopping_signal = bool(platform_hits or category_hits)

    if not (price_signal and shopping_signal):
        return None

    # 5. 打分：价格类命中权重 2，其余命中权重 1
    score = len(price_hits) * 2 + len(platform_hits) + len(category_hits)

    # 平台标签优先取最长命中词，避免「拼多多」被「多多」覆盖
    platform = ""
    for word in sorted(platform_hits, key=len, reverse=True):
        platform = PLATFORM_ALIASES.get(word, word)
        break

    tags: list[str] = []
    for word in price_hits + platform_hits + category_hits:
        if word not in tags:
            tags.append(word)

    published: datetime | None = raw.get("published")
    return {
        "id": make_id(title, raw["url"]),
        "title": title,
        "url": raw["url"],
        "description": description[:220],
        "source": raw.get("source", ""),
        "platform": platform or "线报",
        "price": price,
        "price_text": f"¥{price:g}" if price is not None else "见原文",
        "score": score,
        "tags": tags[:7],
        "published_at": published.isoformat(timespec="seconds") if published else "",
        "published_ts": int(published.timestamp()) if published else 0,
        "is_new": False,
    }


def fetch_feed(feed: dict[str, Any], timeout: int) -> bytes:
    """抓取单个 RSS 源，返回原始字节。"""
    if requests is None:
        raise RuntimeError("缺少 requests 依赖，请先执行 pip install -r requirements.txt")
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml, */*",
        "Accept-Language": "zh-CN,zh;q=0.9",
    }
    response = requests.get(feed["url"], headers=headers, timeout=timeout)
    response.raise_for_status()
    return response.content


def get_history_ids(history: dict[str, Any]) -> dict[str, str]:
    """兼容 dict / list 两种历史格式，统一为 {id: first_seen}。"""
    ids = history.get("ids", {}) if isinstance(history, dict) else {}
    if isinstance(ids, dict):
        return {str(k): str(v) for k, v in ids.items() if k}
    if isinstance(ids, list):
        return {str(item): "" for item in ids if isinstance(item, str)}
    return {}


def build_deals(
    entries: list[dict[str, Any]],
    config: dict[str, Any],
    previous_ids: set[str],
    run_time: str,
) -> list[dict[str, Any]]:
    """过滤、去重、打分、排序，返回最终条目。"""
    max_age_days = int(config.get("max_age_days", 0) or 0)
    cutoff = datetime.now(TZ) - timedelta(days=max_age_days) if max_age_days > 0 else None

    best: dict[str, dict[str, Any]] = {}
    for raw in entries:
        published = raw.get("published")
        if cutoff is not None and published is not None and published < cutoff:
            # 丢弃过旧线报，避免搜索类 RSS 返回几个月前的内容
            continue
        deal = evaluate(raw, config)
        if not deal:
            continue
        existing = best.get(deal["id"])
        if existing is None or deal["score"] > existing["score"]:
            best[deal["id"]] = deal

    deals = list(best.values())
    for deal in deals:
        deal["is_new"] = deal["id"] not in previous_ids
        # 没有发布时间时用本次运行时间兜底，保证页面时间列可用
        if not deal["published_at"]:
            deal["published_at"] = run_time
    if not deals:
        return []

    deals.sort(key=lambda d: (d["score"], d["published_ts"]), reverse=True)
    return deals


def push_notification(new_deals: list[dict[str, Any]]) -> None:
    """向 Server酱 或钉钉机器人推送新发现；未配置时静默跳过。"""
    webhook = os.environ.get("PUSH_WEBHOOK", "").strip()
    if not webhook or not new_deals:
        return
    if requests is None:
        log("缺少 requests 依赖，跳过推送")
        return

    top = new_deals[:10]
    lines = [
        f"### 购物捡漏雷达 · 发现 {len(new_deals)} 条新线报",
        "",
    ]
    for deal in top:
        title = deal["title"][:60]
        lines.append(
            f"- [{title}]({deal['url']})｜{deal['platform']}｜{deal['price_text']}"
        )
    if len(new_deals) > len(top):
        lines.append(f"- 其余 {len(new_deals) - len(top)} 条请打开页面查看")
    lines.append("")
    lines.append("> 仅信息提醒，购买请自行前往平台完成。")
    content = "\n".join(lines)

    try:
        if "dingtalk" in webhook:
            # 钉钉自定义机器人
            resp = requests.post(
                webhook,
                json={
                    "msgtype": "markdown",
                    "markdown": {
                        "title": f"捡漏雷达：{len(new_deals)} 条新线报",
                        "text": content,
                    },
                },
                timeout=10,
            )
        else:
            # Server酱（sctapi.ftqq.com / sc.ftqq.com）
            resp = requests.post(
                webhook,
                data={
                    "title": f"捡漏雷达：{len(new_deals)} 条新线报",
                    "desp": content,
                },
                timeout=10,
            )
        resp.raise_for_status()
        log(f"已推送 {len(new_deals)} 条新线报到 Webhook")
    except Exception as exc:  # 推送失败不影响扫描主流程
        log(f"Webhook 推送失败（已忽略）：{exc}")


def run_scan(config_path: Path, out_dir: Path) -> int:
    """联网扫描主流程。"""
    config = load_json(config_path, None)
    if not isinstance(config, dict):
        log(f"配置文件 {config_path} 缺失或格式错误")
        return 1

    feeds = config.get("feeds") or []
    timeout = int(config.get("request_timeout", 15))
    sleep_seconds = float(config.get("sleep_seconds", 0.8))
    max_items = int(config.get("max_items", 200))

    if not feeds:
        log("config.json 中没有配置任何 RSS 源")
        return 1

    all_entries: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []

    for index, feed in enumerate(feeds):
        name = str(feed.get("name") or feed.get("url") or "未命名源")
        url = str(feed.get("url") or "").strip()
        if not url.startswith(("http://", "https://")):
            errors.append({"source": name, "error": "RSS 地址无效"})
            log(f"跳过 {name}：RSS 地址无效")
            continue

        try:
            content = fetch_feed(feed, timeout)
            entries = parse_feed(content, url)
            for entry in entries:
                entry["source"] = name
            all_entries.extend(entries)
            log(f"抓取 {name}：{len(entries)} 条")
        except Exception as exc:
            errors.append({"source": name, "error": str(exc)[:200]})
            log(f"抓取 {name} 失败：{exc}")

        # 源间限速，避免把公开线报源打挂
        if index < len(feeds) - 1:
            time.sleep(sleep_seconds)

    history_path = out_dir / "history.json"
    history = load_json(history_path, {"updated_at": "", "ids": {}})
    previous_ids = set(get_history_ids(history).keys())

    deals_path = out_dir / "deals.json"
    previous_payload = load_json(deals_path, {})
    if not all_entries and isinstance(previous_payload, dict) and previous_payload.get("deals"):
        # 所有源都抓取失败时保留上次数据，避免页面突然变空
        log(
            "所有线报源均未返回内容，保留上一次的 "
            f"{len(previous_payload['deals'])} 条数据，页面不会被清空"
        )
        return 0

    run_time = now_iso()
    all_deals = build_deals(all_entries, config, previous_ids, run_time)
    new_deals = [deal for deal in all_deals if deal["is_new"]]
    kept = all_deals[:max_items]

    payload: dict[str, Any] = {
        "generated_at": run_time,
        "count": len(kept),
        "new_count": sum(1 for deal in kept if deal["is_new"]),
        "max_price_yuan": float(config.get("max_price_yuan", 9.9)),
        "deals": kept,
    }
    if errors:
        payload["errors"] = errors

    write_json(deals_path, payload)

    # 历史记录所有通过筛选的 id（包括被 max_items 截断的），避免下次重复推送
    ids = get_history_ids(history)
    for deal in all_deals:
        ids.setdefault(deal["id"], run_time)
    ids = dict(
        sorted(ids.items(), key=lambda item: item[1] or "", reverse=True)[:5000]
    )
    write_json(
        history_path,
        {"updated_at": run_time, "count": len(ids), "ids": ids},
    )

    log(
        f"完成：抓取 {len(all_entries)} 条，筛选保留 {len(all_deals)} 条，"
        f"其中新发现 {len(new_deals)} 条；页面展示 {len(kept)} 条"
    )
    if errors:
        log(f"有 {len(errors)} 个源抓取失败，详见 deals.json 的 errors 字段")

    push_notification(new_deals)
    return 0


def build_demo_entries() -> list[dict[str, Any]]:
    """构造 7 条样例（5 条通过、2 条应被过滤），跑完整解析与筛选流程。"""
    now = datetime.now(TZ)
    samples = [
        (
            "拼多多 1分钱抢加厚垃圾袋 100只",
            "https://example.com/deal/1",
            "居家日用，限时秒杀，0.01 元到手，每个账号限购 1 件。",
            now - timedelta(minutes=12),
        ),
        (
            "美团优选 9.9包邮抽纸整箱 24包",
            "https://example.com/deal/2",
            "纸巾家用囤货，白菜价，次日自提。",
            now - timedelta(minutes=36),
        ),
        (
            "京东 0元免费领洗衣液 500g",
            "https://example.com/deal/3",
            "plus 会员专享，需到货自提，数量有限。",
            now - timedelta(hours=1, minutes=5),
        ),
        (
            "淘宝 白菜价手机壳 3.9元包邮",
            "https://example.com/deal/4",
            "多机型可选，数据线同店满减。",
            now - timedelta(hours=2),
        ),
        (
            "拼多多 9块9毛巾三条装",
            "https://example.com/deal/5",
            "纯棉吸水毛巾，家居日用，厨房清洁也能用。",
            now - timedelta(hours=3),
        ),
        (
            "皇马4-2，18分领先",
            "https://example.com/news/6",
            "西甲焦点战，比分新闻，与购物无关。",
            now - timedelta(hours=4),
        ),
        (
            "免费领网盘空间 100G",
            "https://example.com/news/7",
            "注册即送，非实物福利，与购物无关。",
            now - timedelta(hours=5),
        ),
    ]
    items = []
    for index, (title, link, desc, published) in enumerate(samples, start=1):
        items.append(
            "<item>"
            f"<title>{html.escape(title)}</title>"
            f"<link>{html.escape(link)}</link>"
            f"<description>{html.escape(desc)}</description>"
            f"<pubDate>{format_datetime(published)}</pubDate>"
            f"<guid>demo-{index}</guid>"
            "</item>"
        )
    xml_text = DEMO_XML.format(items="\n".join(items))
    entries = parse_feed(xml_text.encode("utf-8"), "https://example.com/demo")
    for entry in entries:
        entry["source"] = "内置样例"
    return entries


def run_demo(config_path: Path, out_dir: Path) -> int:
    """离线演示：不联网，生成 5 条样例到 data/deals.json。"""
    config = load_json(config_path, None)
    if not isinstance(config, dict):
        log(f"配置文件 {config_path} 缺失或格式错误")
        return 1

    run_time = now_iso()
    entries = build_demo_entries()
    deals = build_deals(entries, config, set(), run_time)
    for deal in deals:
        deal["is_new"] = True

    payload = {
        "generated_at": run_time,
        "count": len(deals),
        "new_count": len(deals),
        "max_price_yuan": float(config.get("max_price_yuan", 9.9)),
        "demo": True,
        "deals": deals,
    }
    deals_path = out_dir / "deals.json"
    write_json(deals_path, payload)

    log(f"演示完成：输入 {len(entries)} 条，通过筛选 {len(deals)} 条（预期 5 条）")
    log(f"已写入 {deals_path}，未修改 history.json")
    for deal in deals:
        log(f"  {deal['platform']}｜{deal['price_text']}｜{deal['title']}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="购物捡漏雷达：抓取并筛选公开线报")
    parser.add_argument("--demo", action="store_true", help="使用内置样例离线生成报告")
    parser.add_argument("--config", default=str(DEFAULT_CONFIG), help="配置文件路径")
    parser.add_argument("--out-dir", default=str(DATA_DIR), help="数据输出目录")
    args = parser.parse_args()

    out_dir = Path(args.out_dir)
    config_path = Path(args.config)

    if args.demo:
        return run_demo(config_path, out_dir)
    return run_scan(config_path, out_dir)


if __name__ == "__main__":
    sys.exit(main())
