# 购物捡漏雷达 shopping-radar

聚合拼多多、美团、京东、淘宝等平台的**公开优惠线报**，尽早发现「1 分钱垃圾袋」「9.9 包邮纸巾」这类便宜实用的日用品，把结果整理成一个可直接浏览的静态页面。

> **合规边界：本工具只做信息发现与提醒，不代替用户下单。**
> 不实现自动下单、自动领券、批量注册、模拟登录态，不利用 BUG 价格漏洞，不绕过任何平台风控。所有购买行为、价格判断与风险都由用户本人完成。

## 工作原理

```
公开 RSS/Atom 线报源
        │
        ▼
GitHub Actions（定时 / 手动触发）
        │  运行 scripts/scan.py
        │  抓取 + 解析 + 双重信号过滤 + 打分 + 去重
        ▼
data/deals.json 与 data/history.json
        │  git commit && push 回 main
        ▼
GitHub Pages 静态页面
        │  同源 fetch('data/deals.json')
        ▼
用户浏览 → 点击「去平台看看」→ 自行到平台下单
```

- 抓取只发生在 GitHub Actions 中，前端不做第三方跨域请求，因此没有 CORS 问题。
- 页面是纯静态 HTML/CSS/JS，无框架、无构建步骤、无外部 CDN 依赖。
- 密钥只从 GitHub Actions Secrets 注入环境变量，仓库代码与页面中不含任何明文密钥。

## 目录结构

```
.
├── .github/workflows/scan.yml   # 定时扫描 + 手动触发 + 数据回写
├── assets/
│   ├── app.js                   # 读取本地 JSON、筛选与渲染
│   └── style.css                # 暗色主题与响应式样式
├── data/
│   ├── deals.json               # 页面数据（由 Actions 生成）
│   └── history.json             # 已推送过的 id 记录（用于标记「新发现」）
├── scripts/scan.py              # Python 3.11 抓取、过滤、生成脚本
├── config.json                  # RSS 源与过滤词配置
├── favicon.ico                  # 站点小图标
├── index.html                   # 静态页面
└── requirements.txt
```

## 一、GitHub 设置

### 1. 开启 GitHub Pages

仓库 **Settings → Pages**：

- **Source** 选择 `Deploy from a branch`
- **Branch** 选择 `main`，目录选择 `/ (root)`
- 保存后等待一两分钟，页面地址为 `https://<用户名>.github.io/shopping-radar/`

页面通过相对路径读取 `data/deals.json`，与 Pages 子路径兼容。

### 2. 开启 Actions 写权限

仓库 **Settings → Actions → General → Workflow permissions**：

- 选择 **Read and write permissions**（workflow 中已声明 `permissions: contents: write`，部分仓库设置仍会覆盖它）
- 保存

否则扫描任务能跑，但最后一步 `git push` 会失败。

### 3. 配置 Secrets（可选）

仓库 **Settings → Secrets and variables → Actions → New repository secret**：

| 名称 | 是否必填 | 说明 |
| --- | --- | --- |
| `PUSH_WEBHOOK` | 否 | 新发现推送地址。支持 Server酱 与钉钉自定义机器人 Webhook。不配置时静默跳过推送。 |

- Server酱：填写 `https://sctapi.ftqq.com/<你的SendKey>.send`
- 钉钉：填写 `https://oapi.dingtalk.com/robot/send?access_token=<你的token>`

代码只读取 `os.environ["PUSH_WEBHOOK"]`，不会写入仓库或页面。

### 4. 运行方式

- **定时**：`.github/workflows/scan.yml` 默认 `cron: "*/55 * * * *"`（每小时 :00 与 :55 触发）。GitHub Actions 的 cron 最小粒度为 5 分钟，不建议调得过密，避免给线报源造成压力。
- **手动**：Actions → 左侧「扫描线报」→ **Run workflow**，选择 `main` 分支执行。
- 每次运行后，若数据有变化，workflow 会自动 `git commit && push` 回 `main`，Pages 随之更新。

## 二、本地验证

环境要求：Python 3.11。

```bash
# 1. 安装依赖（--demo 模式其实不需要，但正式抓取需要 requests）
python3 -m pip install -r requirements.txt

# 2. 离线生成 5 条样例数据（不联网，验证过滤逻辑与页面渲染）
python3 scripts/scan.py --demo

# 3. 启动静态服务器并打开页面
python3 -m http.server 8000
# 浏览器访问 http://localhost:8000
```

> 不要直接双击 `index.html` 用 `file://` 打开：浏览器会阻止 `fetch` 读取本地 JSON。请使用 Pages 或本地 HTTP 服务。

正式联网扫描：

```bash
python3 scripts/scan.py
```

脚本会依次抓取 `config.json` 中的 RSS 源（源间 sleep 0.8 秒），生成 `data/deals.json` 与 `data/history.json`。单个源失败不会中断整体任务，错误会写进 `deals.json` 的 `errors` 字段。

`--demo` 使用 7 条内置样例，其中 5 条应通过筛选，另外 2 条（比分新闻、免费网盘）用于验证过滤规则；它只写 `deals.json`，不改动 `history.json`。

## 三、调整过滤精度

所有规则都在 `config.json` 中，改完无需改代码。核心判定要求**同时满足**：

1. **价格信号**：命中任一 `price_words`，或从文本解析出的价格 ≤ `max_price_yuan`；
2. **购物信号**：命中任一 `platform_words` 或 `category_words`。

另外两条硬性约束：

- 命中任一 `exclude_words` → 直接丢弃；
- 解析出的最低价 > `max_price_yuan` → 直接丢弃（即使命中了「秒杀」等价格词）。

### 常用字段

| 字段 | 作用 | 调整建议 |
| --- | --- | --- |
| `max_price_yuan` | 到手价上限，默认 `9.9` | 想更严格就改小（如 `5`）；想放宽就改大 |
| `max_age_days` | 只保留最近多少天的线报，默认 `14` | 设为 `0` 可关闭时间过滤 |
| `platform_words` | 平台词 | 增加「唯品会」「苏宁」等平台 |
| `price_words` | 便宜信号词 | 增加「清仓」「补贴价」「1折」等 |
| `category_words` | 实物品类词 | 增加「牙刷」「拖鞋」「垃圾袋」等 |
| `exclude_words` | 排除词 | 已包含「售罄」「过期」「已结束」，可继续补充非实物词 |
| `feeds` | RSS/Atom 源列表 | 默认含「没得比」日用/家居分类，以及基于 SMZDM 搜索的拼多多 9.9/包邮/日用/1 元/垃圾袋/白菜关键词源 |
| `max_items` | 页面最多展示条数，默认 200 | 数据太多时可调小 |
| `sleep_seconds` | 源间休眠秒数，默认 0.8 | 保持不低于 0.8，避免打挂线报源 |
| `request_timeout` | 单源请求超时秒数，默认 15 | 网络差可调大 |

### 价格解析规则

- 优先级：标题中的「【￥59.90】」这类**明确成交价** > 标题中的价格 > 描述中的价格。
- 支持：`¥9.9` / `9.9元` / `9毛`（0.9 元）/ `1分钱`（0.01 元）/ `9块9`（9.9 元）/ `9块`（9 元）/ `9.9包邮`。
- **「分」必须紧跟「钱」才算价格**（`\d+分钱`），所以「皇马 4-2，18 分领先」不会被误判成 0.18 元。
- 同一段文本中出现多个价格时，取最小值作为到手价。
- 描述里常见「1 元礼金」「满 200 减 25 元」等优惠信息，优先用标题成交价可以避免把这些数字误当成商品价格。

### 想更精确时

- 发现误报：把对应词加入 `exclude_words`，或收紧 `category_words`。
- 发现漏报：补充 `price_words` / `category_words`；必要时提高 `max_price_yuan`。
- 建议先改 `config.json`，再手动触发一次 Actions，观察页面结果；`--demo` 只验证流程，不反映真实源内容。

## 四、数据格式

`data/deals.json`：

```json
{
  "generated_at": "2026-12-10T14:30:00+08:00",
  "count": 1,
  "new_count": 1,
  "max_price_yuan": 9.9,
  "deals": [
    {
      "id": "a1b2c3d4e5f6a7b8",
      "title": "拼多多 1分钱抢加厚垃圾袋 100只",
      "url": "https://example.com/deal/1",
      "description": "居家日用，限时秒杀……",
      "source": "什么值得买 · 白菜党",
      "platform": "拼多多",
      "price": 0.01,
      "price_text": "¥0.01",
      "score": 6,
      "tags": ["1分钱", "拼多多", "垃圾袋"],
      "published_at": "2026-12-10T14:18:00+08:00",
      "is_new": true
    }
  ]
}
```

`data/history.json` 记录已经推送过的 id：

```json
{
  "updated_at": "2026-12-10T14:30:00+08:00",
  "count": 1,
  "ids": { "a1b2c3d4e5f6a7b8": "2026-12-10T14:30:00+08:00" }
}
```

## 五、常见问题

- **抓取全部失败？** 默认使用「没得比」公开 RSS；如果对方限制访问或改版，请替换 `config.json` 中 `feeds` 的地址。脚本在所有源都失败时会保留上一次数据，页面不会突然清空。
- **拼多多没有数据？** 拼多多源使用公共 RSSHub 镜像 `rsshub.woodland.cafe` 搜索什么值得买的关键词（如「拼多多 9.9」「拼多多 包邮」）。镜像不可用时可换成自建 RSSHub 的 `/smzdm/keyword/...` 路由，或调整 `feeds` 中的关键词。
- **页面一直显示「暂无数据」？** 先到 Actions 页面确认扫描任务成功，再确认 `data/deals.json` 已提交到 `main`，最后检查 Pages 是否部署完成。
- **没有收到推送？** 检查 `PUSH_WEBHOOK` Secret 名称是否正确、Webhook 是否有效；没有新条目时不会推送。

## 免责声明

本项目仅用于学习与技术演示，聚合的是公开可访问的线报信息。价格、库存、活动规则均以对应平台页面为准；不保证信息准确、及时或可用。请遵守各平台用户协议与相关法律法规，理性消费。
