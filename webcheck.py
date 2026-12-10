"""前端静态检查：JS 语法 + HTML/JS 的元素 id 一致性 + 关键 API 路径使用。"""

import json
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
HTML = (HERE / "web" / "index.html").read_text(encoding="utf-8")
CSS = (HERE / "web" / "styles.css").read_text(encoding="utf-8")
JS = (HERE / "web" / "app.js").read_text(encoding="utf-8")

problems = []

# 1. JS 语法
node = r"C:\Users\MC225\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\node\bin\node.exe"
try:
    res = subprocess.run([node, "--check", str(HERE / "web" / "app.js")], capture_output=True, text=True)
    if res.returncode != 0:
        problems.append("JS 语法错误：" + res.stderr.strip()[:400])
except FileNotFoundError:
    print("（跳过 node --check：找不到 node）")

# 2. HTML 里定义的 id
html_ids = set(re.findall(r'\bid="([^"]+)"', HTML))
# 3. JS 里用 $("#id") 引用的 id；动态渲染的 id 也算"存在"
js_ids = set(re.findall(r'\$\("#([A-Za-z0-9_-]+)"', JS))
dynamic_ids = set(re.findall(r'id="([A-Za-z0-9_-]+)"', JS))
missing = sorted(js_ids - html_ids - dynamic_ids)
if missing:
    problems.append("JS 引用了 HTML 中不存在的 id：" + ", ".join(missing))

# 4. 动态模板里的 id 都应该被绑定，否则就是死代码
unbound = sorted(dynamic_ids - js_ids - {"toSettings", "retryJob", "retryList", "tryDemo"})
if unbound:
    problems.append("动态 id 没有绑定事件（可能写错了 id）：" + ", ".join(unbound))

# 5. CSS 大括号配平
if CSS.count("{") != CSS.count("}"):
    problems.append(f"CSS 大括号不配平：{CSS.count('{')} vs {CSS.count('}')}")

# 6. CSS 用到的关键类是否都在 HTML/JS 里出现（抽检）
for cls in ("item", "panel", "action-bar", "lib-card", "toast", "chip", "switch"):
    if cls not in HTML and cls not in JS:
        problems.append(f"CSS 类 .{cls} 没有被使用")

# 7. 前端调用的接口是否都在 webapp.py 里
webapp = (HERE / "webapp.py").read_text(encoding="utf-8")
for path in set(re.findall(r'["\'`]/(api/[a-z]+)', JS)):
    if path not in webapp:
        problems.append(f"前端调用了后端未实现的接口：/{path}")

# 8. 关键文案
for needle in ("今天读什么", "报告库", "模型设置"):
    if needle not in HTML:
        problems.append(f"页面缺少文案：{needle}")

print(json.dumps({"problems": problems}, ensure_ascii=False, indent=2))
sys.exit(1 if problems else 0)
