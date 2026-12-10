# jp-news：日语新闻精读流水线

每天一条命令，把 NHK NEWS WEB EASY 的当天新闻变成一份可以打印的讲义：

**采集**（自带假名的原文）→ **浓缩改写**（约 900–1100 字）→ **假名标注** → **分段中文翻译** → **核心词汇提取 + 黄色高亮**。

产物是**一个自包含的 HTML 文件**，双击就能读，断网也能读，可以直接打印成 PDF。

```
python main.py --demo      # 不联网、不花钱，先看效果
python main.py             # 抓今天最新的 2 篇，调模型出报告
```

---

## 1. 它解决什么

| 环节 | 手工做 | 现在 |
| --- | --- | --- |
| 选材 | 打开 NHK Easy，挑一篇，复制正文 | 自动取当天列表，按时效排序 |
| 注音 | 逐字查读音，或在浏览器插件里点 | 原文自带 `<ruby>`，模型只需保留 |
| 浓缩 | 一边删一边改写，容易越改越像摘要 | 一次调用统一改写，语气统一为 です・ます |
| 翻译 | 整篇丢进翻译器，段落对不上 | 段落级绑定，日文一段、中文一段 |
| 选词 | 凭感觉圈，圈完忘了为什么 | 文末 12–18 词，附读音、释义、原文用例 |
| 排版 | Word 里手动标黄 | `<mark>` 自动高亮，可一键关掉 |

不用装任何第三方库，只用 Python 标准库（3.11+）。

---

## 2. 目录结构

```
jp-news/
├── main.py              # 命令行入口：采集 → 处理 → 输出
├── pipeline.py          # 流水线核心：generate() / save()，CLI 与网页版共用
├── collector.py         # 采集层：NHK Easy 列表 JSON + 正文 HTML（保留 ruby）
├── nhk_rss.py           # 采集层备胎：NHK 新闻 RSS（Easy 站被墙时用，标题 + 导语）
├── prompt.py            # 处理层：提示词模板（约束最多的一块）
├── llm.py               # 处理层：OpenAI / DeepSeek / Anthropic 调用，纯 urllib
├── report.py            # 模型输出的解析与数据模型；顺带导出 Markdown
├── furigana.py          # 假名解析、ruby 渲染、跨节点词汇高亮
├── render.py            # 输出层：单文件 HTML（CSS 内联，含打印样式）
├── brief.py             # 摘要版：中文摘要 + 词表 + 原文链接（公开站点用）
├── export_static.py     # 把摘要导出成静态站（dist/，可直接托管）
├── .github/workflows/daily.yml  # 每天定时生成 + 发布 GitHub Pages
├── offline.py           # 降级：不调模型时出「原文摘录版」
├── webapp.py            # 网页版后端：http.server + 后台任务 + JSON 接口
├── web/                 # 网页版前端：index.html / styles.css / app.js（原生 JS）
├── doctor.py            # 环境体检：DNS / TCP / HTTPS / API key，一眼看出为什么抓不到
├── selftest.py          # 20 项自检，不联网
├── webtest.py           # 网页版接口端到端测试（需先启动服务）
├── webcheck.py          # 前端静态检查：JS 语法、id 一致性、接口对齐
├── config.example.toml   # 配置示例（复制成 config.toml）
├── run_daily.bat        # Windows 每日任务用的一行包装
├── run_web.bat          # 双击启动网页版
├── fixtures/            # 离线样例：两篇模拟原文 + 一份模拟模型输出
└── out/                 # 生成的 .html / .md / .json
```

---

## 3. 五分钟跑通

### 网页版（推荐）

```powershell
cd jp-news
python main.py --serve        # 或双击 run_web.bat
```

浏览器会打开 <http://127.0.0.1:8765/>。左侧勾选两三篇 → 点「生成报告」，右侧实时显示进度和报告预览。没配 key 时：

- 打开右上角「演示数据」，用内置样例看完整效果（不联网、不调 API）；
- 或点「只出摘录」，生成原文版（不调模型）。

页面里的「设置」可以填 provider / model / key，key 只写在本机；不勾「记住」时仅本次运行有效。

### 命令行

```powershell
python main.py --check        # 环境体检：DNS / 连接 / NHK / API key
python main.py --selftest     # 先确认环境正常（不联网）
python main.py --demo         # 用 fixtures/ 里的样例走完整流程
start out\jpnews-*.html       # Windows 打开最新报告
```

### NHK Easy 打不开的时候

`www3.nhk.or.jp`（Easy）在很多网络里直接连不上，但 `www.nhk.or.jp/rss/news/cat0.xml` 是通的。
加 `--source rss` 就换成 NHK 新闻 RSS：拿到的是当天真实新闻的**标题 + 100–200 字导语**，
一次取 6 条正好凑成一篇日报，提示词也换成「一条一段」的版本（`build_digest_prompt`）：

```powershell
python main.py --source rss --count 6 --brief   # 摘要版：中文摘要 + 词表 + 原文链接
python main.py --source rss --count 6           # 精读版：日文改写 + 假名 + 逐段翻译
```

网页版右上角有 **Easy / RSS** 切换，切到 RSS 就是同一套流程，不用改命令。
已经生成的样例：[报告 HTML](out/jpnews-2026-12-11-nd-20261210de89778-6篇.html)、[页面截图](out/preview-site.png)、[报告截图](out/preview-report.png)。

**抓不到新闻？先跑体检**，它会把「没网」「DNS 被改写」「TLS 被拦」「没 key」区分开：

```
jp-news 环境体检
────────────────────────────────────────────────────
 ✓ Python 版本：3.12.14（需要 3.11+）
 × DNS 解析：www3.nhk.or.jp → 31.13.94.37（19ms）
    → 解析到了不相关的 IP（典型 DNS 改写）：本机大概率没有真正的出网权限
 × TCP 443：连接失败：TimeoutError: timed out
 × HTTPS 取列表：URLError: <urlopen error timed out>
 ...
────────────────────────────────────────────────────
结论：DNS 被改写到不相关的地址，说明当前网络没有真正出网，换网络后重试。
```

网页版列表加载失败时，错误框里也有「运行诊断」按钮，跑的是同一套检查。

**已经手动存了页面？** 用本地文件也能走完整流程（浏览器 Ctrl+S 存「网页，仅 HTML」）：

```powershell
python main.py --from-file inbox\article.html --count 1
```

`--from-file` 可以重复传多个文件，`out/` 里的报告格式与联网抓取完全一致。

`--demo` 用的是**模拟数据**：两篇手写的 NHK 风格原文（放在 `fixtures/*.html`，结构与真实页面一致），加一份模拟的模型输出（`fixtures/demo_model_output.txt`）。它验证的是「解析 → 排版 → 高亮」这一段，不会访问网络，也不会调用 API。

### 网页版长什么样

```
┌──────────┬──────────────────────────────────────────────────────┐
│ 語 jp-news│ STUDIO                                               │
│  生成     │ 今天读什么                        [演示数据] [刷新] │
│  报告库   │ (2026-12-10 2) (2026-12-09 1)                        │
│  设置     │ ┌─────────────────────────┐ ┌────────────────────┐ │
│           │ │ ☑ 図書館で電子書籍の…   │ │ REPORT READY       │ │
│ ● deepseek│ │   18:00  k1000000001    │ │ 図書館と駅で…      │ │
│   未配置   │ ├─────────────────────────┤ │ 873字 7段 15词     │ │
│    key    │ │ ☑ 駅に自動翻訳の機械    │ │ [打开][MD][CSV]    │ │
│           │ │   12:00  k1000000002    │ ├────────────────────┤ │
│           │ └─────────────────────────┘ │  (报告 iframe)     │ │
│           │ 2 篇已选     [只出摘录][生成]│                    │ │
└──────────┴──────────────────────────────────────────────────────┘
```

网页版只监听 `127.0.0.1`，**没有鉴权，不要直接暴露到公网**。想放到服务器上给别人用，至少要加一层反向代理的 Basic Auth，并把 `--host` 改成内网地址。

> **key 的存放**：勾了「记住」会明文写进 `jp-news/.webapp-settings.json`（仅本机）。这个目录别同步到网盘、别提交到 git；把 key 发给别人或贴进聊天窗口后，建议去控制台删掉重建一个。

#### 接口一览（想接自己的前端时看这里）

| 方法 | 路径 | 作用 |
| --- | --- | --- |
| GET | `/api/status` | 当前 provider / model / 是否已配置 key |
| GET | `/api/news?source=easy\|rss&demo=1&refresh=1` | 按日期分组的新闻列表（缓存 10 分钟） |
| POST | `/api/generate` | `{ids, demo, mode:"llm"\|"local", source}` → 返回 `job.id` |
| GET | `/api/job/<id>` | 任务进度：`status` / `step` / `pct` / `log` / `result` |
| GET | `/api/reports` | 报告库（读 `out/*.json` 边车文件） |
| GET | `/api/doctor` | 环境体检（网页版错误框里的「运行诊断」调它） |
| GET | `/api/export/<base>.csv` | Anki 词表（UTF-8 BOM，Excel 直接打开） |
| POST | `/api/settings` | 保存 provider / model / key |
| GET | `/reports/<file>` | 直接访问生成的 HTML / MD |

任务在后台线程跑，生成一份报告（含两次模型调用）大约 20–60 秒，前端每 800 ms 轮询一次，所以中途关掉页面也不会打断生成。

---

## 4. 接上模型

三选一，都只需要一个环境变量：

```powershell
# DeepSeek（最便宜，先试这个）
$env:JNEWS_PROVIDER="deepseek"; $env:DEEPSEEK_API_KEY="sk-..."

# OpenAI
$env:JNEWS_PROVIDER="openai";   $env:OPENAI_API_KEY="sk-..."

# Anthropic
$env:JNEWS_PROVIDER="anthropic";$env:ANTHROPIC_API_KEY="sk-ant-..."
```

或者复制 `config.example.toml` 为 `config.toml` 填 `provider` / `model` / `api_key`。命令行临时改模型：

```powershell
python main.py --count 2                          # 默认合并当天最新 2 篇，凑够 ~1000 字
python main.py --date 2026-12-09 --count 1        # 指定日期
python main.py --id k1000000001                   # 指定新闻
python main.py --list                             # 只列标题，不花钱
python main.py --no-llm                           # 不调模型，只出原文摘录
```

**成本**：一次调用大约 2–4 千输入 token、2 千输出 token。按常见价格，DeepSeek 一次不到一分钱，GPT-4o-mini 也在同一量级，Claude Sonnet 大约几毛钱。一天一条，一个月几块钱以内（具体以各家官网为准）。

**密钥不要写进代码或提交到仓库**：`config.toml` 已经在使用说明里标为「本地文件」。

---

## 5. 每天怎么用

### 手动

```powershell
python main.py --open
```

### 定时（Windows 任务计划）

```powershell
schtasks /Create /TN "jp-news" /SC DAILY /ST 07:30 ^
  /TR "C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe -NoProfile -Command \"cd 'D:\jp-news'; python main.py --count 2\""
```

或者直接让任务计划指向 `run_daily.bat`（里面已经处理了工作目录和 UTF-8）。

### 建议的阅读方式

1. 先读日文，不看中文；卡住的地方看 `<rt>` 假名，而不是看译文。
2. 读完一段再扫一眼中文，确认自己没读错。
3. 只背文末 12–18 个词，它们是从这篇里选的，隔天在下一篇里会自然复现。
4. 点「假名 開」可以关掉注音做二刷，点「高亮 開」可以关掉黄色做裸读。

---

## 6. 输出长什么样

`out/jpnews-2026-12-10-k1000000001-k1000000002.html`：

- **页头**：标题、生成日期、日文字数、段落数、词汇数、原文链接（可点回 NHK 核对）
- **正文**：每段日文（汉字上方假名）+ 紧随其后的中文译文（左侧竖线区分）
- **词表**：词形 / 读音 / 释义 / 原文用例，词形本身就带黄色高亮
- **工具条**：假名开关、高亮开关、打印
- **打印**：自动隐藏工具条、保留黄色底色、按段落避免跨页断开
- **深色模式**：跟随系统

同时会写一份同名 `.md`（带 `漢字（かんじ）` 注音和词表表格），方便丢进 Obsidian / Anki。

**高亮规则**：模型只负责给词表，高亮由脚本在纯文本层匹配后回填，所以

- 同一个词在正文里出现几次就标几次；
- `貸し出し` 这种被假名切成好几段的词也能整词标上（不会漏）；
- 模型就算忘了标注，也不影响高亮。

---

## 7. 几个刻意的设计取舍

**为什么不用 `---` 分隔的 Markdown，而用 `#S / #Z / #V` 行首标记？**
Markdown 里段落、译文、词表混排，靠空行或 `---` 切分，模型随手加个粗体、缩进、编号就会错位。行首标记即使被加了 `**`、全角 `＃`、缩进，也能稳定切分；切不出来时还会带着错误信息重试一次（`main.py` 里的 repair 分支）。解析器容忍：代码围栏、全角井号、`##S`、`S:`、行首编号、`::` / `｜` / `|` / Tab 分隔的词表行。

**为什么默认合并两篇，而不是硬凑 1000 字？**
NHK Easy 单篇通常 500–800 字。把「浓缩到 1000 字」当死指标，模型只能注水、重复、加评论——这恰好是精读材料最忌讳的。所以默认 `--count 2`，提示词给的是「900–1100 字，且不得新增事实，原文短就按原文长度」。想要一篇一报告就 `--count 1`。

**为什么不让模型自己判断哪里该注音？**
提示词明确规定：只标汉字部分、只标初出、同一词第二次不再标（`始（はじ）める`、`貸（か）し出（だ）し`、`静（しず）か`）。不写清楚，1000 字里会满屏重复注音，读起来比不注音还累。

**为什么只用标准库？**
这个脚本每天跑一次，装了 `requests` + `BeautifulSoup` 之后，最可能坏的地方就是依赖和 Python 环境。`urllib` + `html.parser` 已经够用，`tomllib` 是 3.11 自带的。整个目录可以直接拷到另一台电脑上跑。

**为什么原文用 NHK Easy 而不是 Yahoo RSS？**
NHK Easy 的正文汉字全部包在 `<ruby>` 里，假名准确率 100%，模型只做「浓缩 + 翻译」，不猜读音。Yahoo 头条的正文没有注音，也没有面向学习者的简化用词，作为「当天素材不够」的补充更合适（`collector.fetch_news_list()` 换成 RSS 解析即可，接口是同一个 `Article` 结构）。

---

## 8. 降级路径

| 情况 | 做法 |
| --- | --- |
| 还没配 API key | `--no-llm`：原文摘录 + 粗略词表，排版照旧 |
| API 额度用完 / 宕机 | 同上，先把当天的原文存下来 |
| 模型输出格式崩了 | 自动重试一次；仍失败会把原始输出存到 `out/failed-output.txt`，报告不会丢 |
| 完全不想用命令行 | 用 `--demo` 生成的 HTML 当模板，每天手动替换正文即可 |

---

## 9. 排错

| 现象 | 原因 / 处理 |
| --- | --- |
| `拉取新闻列表失败` | 网络或 NHK 域名不可达；先试 `--demo` / 网页版「演示数据」确认程序本身正常 |
| 终端里日文是乱码 | Windows 控制台默认 GBK；`main.py` 已把 stdout 切到 UTF-8，若仍乱码加 `chcp 65001` 或 `set PYTHONIOENCODING=utf-8` |
| `模型输出无法解析` | 模型没守格式。换模型（DeepSeek/Claude 通常更稳）、降低 `temperature` 到 0.2，或把 `out/failed-output.txt` 贴回模型让它改 |
| 报告里某段没有假名 | 该段汉字在原文里就没有 ruby，或模型漏注。黄色高亮与译文不受影响 |
| 页面结构变了 | `collector.parse_article_html()` 有兜底：找不到 `#js-news-body` 就退回「全页带 ruby 的 `<p>`」。真改了版，改这一个函数即可 |
| 词表里读音空着 | 模型把读音塞进了释义，解析器有兜底；仍为空说明模型漏了字段，重新生成一次 |
| 网页版打不开 | 端口被占用时会自动往后试 10 个（8765→8774），看启动那一行打印的实际地址 |
| 网页版点了生成没反应 | 看右侧面板的错误卡片；未配 key 时提示会直接跳到「设置」 |
| 网页版列表一直转圈 | 后端在等 NHK，超时 12 秒后会给出错误；本机没外网就用「演示数据」 |
| NHK Easy 连不上，但能打开新闻页 | 换成 RSS 源：网页版切到 **RSS**，或命令行 `--source rss` |
| 填了 key 仍提示未配置 | key 会做基本校验：少于 16 位、带空格、或以 `.json` 结尾（误填文件名）都会被忽略 |

---

## 10. 已知限制

- **假名准确性取决于模型**。原文 ruby 是准的，但浓缩改写后新增/改写的句子由模型注音，仍可能出错（尤其是人名、地名、数字+量词）。重要内容建议回原文核对——页头的链接就是干这个的。
- **词表是模型选的**，不保证覆盖该篇的语法点；配合 `--count 2` 时，两篇文章的难词会被合并排序。
- **同一天同一批新闻会覆盖同名报告**（文件名 = 日期 + 新闻 ID），想留版本就把 `out/` 里的文件换个名字。
- **网页版没有账号体系**，任务状态只存在内存里：重启服务后「进行中」的任务会丢，已生成的报告不受影响。
- **只做了 NHK Easy**。Yahoo / 朝日等源需要另写一个 `collect_xxx()`，返回同样的 `Article` 即可复用后面全部流程。

---

## 11. 让别人也能用

现在这个站只在你自己的电脑上（`127.0.0.1`）。要让别人打开，有三条路，成本与风险差很多。

### A. 同一个局域网里给同学看

```powershell
python webapp.py --host 0.0.0.0 --port 8765
```

然后别人用 `http://你的内网IP:8765/`。适合宿舍/教室；**不要**把 `--host` 改成公网可访问，它没有登录，等于把 API key 送人。

### B. 每日静态站（推荐）

精读内容读者只需要「看」，不需要现场生成。所以最省事、最安全的做法是：每天生成一份**学习卡**，导出成静态网页，扔到 GitHub Pages / Vercel / 对象存储：

```powershell
python main.py --source rss --lesson            # 生成学习卡（摘要 + 单词 + 语法 + 原创例句 + 小题）
python export_static.py                          # 导出 dist/
```

**学习卡是什么**：每张卡 = 一句中文摘要 + 3–5 个单词（词形/读音/释义）+ 1 个语法点（接续/说明/JLPT 级别）+ 2 个原创例句 + 1 道 3 选 1 小题。新闻只留**标题引用和原文链接**，语法讲解、例句、题目都是原创——这是能公开、甚至能卖的前提。

代码里还有两道机器检查：例句或题目如果和原文导语有 ≥10 字连续重合，直接丢弃；摘要如果不是中文（模型偶尔会写日文），也丢弃。宁可少一条，也不搬原文。

`dist/` 整个目录就是网站，没有任何后端，也就不存在 key 泄露、被刷爆额度的风险。仓库里已经放好 `.github/workflows/daily.yml`：每天北京时间 06:00 拉一次 NHK RSS、生成摘要、提交历史、发布到 Pages。你只需要：

1. 把项目推到 GitHub（**仓库设为 private 更稳妥**，理由见下面的版权提醒）；
2. Settings → Secrets → Actions 里加 `DEEPSEEK_API_KEY`；
3. Settings → Pages → Source 选「GitHub Actions」；
4. 首次手动 Run workflow 一次。

站点地址就是 GitHub 给的那个：`https://<你的用户名>.github.io/<仓库名>/`。**不用买域名**——够分享、够长期用，别人点开就能看。

（真的想要短地址再说：`export_static.py --cname 你的域名` 会生成 `CNAME`，其余照 GitHub Pages 的自定义域名流程走。**不要**在没用域名时留 `CNAME` 文件，否则 Pages 会把站点绑到你没有的域名上，反而打不开。）

### C. 公网交互站（真要让人点「生成」）

等于「任何人点一下，你付一次 API 钱」，上线前必须补四件事，缺一个都可能被刷：

| 要补的 | 为什么 |
| --- | --- |
| 关闭「设置」页 / 加管理员口令 | 否则任何人都能改你的 provider 和 key |
| key 只走服务器环境变量 | 页面上永远不接受用户输入 key |
| 按 IP 限流 + 每日总额 | 一个脚本就能把你的余额刷光 |
| 生成结果按「日期 + 新闻源」缓存 | 同一天的日报只调用一次 API，所有人共用 |

一台 1 核 1G 的云主机就够，境外机房更合适（`www3.nhk.or.jp` 在国内多数网络连不上，RSS 可以）。跑法和本地一样，前面套一层 Caddy 拿 HTTPS：

```
# /etc/caddy/Caddyfile
jpnews.example.com {
    reverse_proxy 127.0.0.1:8765
}
```

systemd 单元：

```ini
[Unit]
Description=jp-news
After=network.target

[Service]
WorkingDirectory=/opt/jp-news
Environment=DEEPSEEK_API_KEY=sk-...
ExecStart=/usr/bin/python3 webapp.py --port 8765 --no-open
Restart=always

[Install]
WantedBy=multi-user.target
```

### 版权：这一条比技术更值得先想

NHK 的报道有版权。**自己学习、改写、标注完全没问题**；但把改写+翻译后的整段内容公开挂在网上，属于对他人作品的二次利用，严格来说需要授权。想公开的话，稳妥做法是：

- 站点只放**摘要**（几行要点）+ 生词表 + 原文链接，正文回 NHK 看；
- 或者只在自己朋友圈/班级内部分享，不挂公网；
- 商业用途就别想了。

`.github/workflows/daily.yml` 生成的就是摘要版（`--brief`），公开托管没有版权问题；如果你想让仓库里的历史也能看完整精读，`export_static.py --with-reports` 会把它们一起导出——那种情况建议仓库保持 private。

---

## 12. 自检

```powershell
python main.py --check        # 环境体检：DNS / TCP / HTTPS / NHK / API key
python main.py --selftest     # 22 项：注音解析、跨节点高亮、HTML 转义、正文剥离、格式容错、Markdown 导出
python webtest.py             # 17 项：接口、任务轮询、报告/CSV 下载、路径穿越（需先启动 webapp.py）
python webcheck.py            # 前端静态检查：JS 语法、id 一致性、接口对齐
python export_static.py       # 静态站导出（dist/）
```
