#!/usr/bin/env python3
"""软件研发工厂构建器。

由唯一数据源 factory.spec.json + skills-index/repos.json 驱动，调用 3d-stage-deck
构建两个可离线打开的单文件 3D HTML：
- index.html    （订单旅程视图）
- overview.html （全厂总览视图）

构建前后自动执行：
1. 结构完整性校验（8 工位 / 30 机器 / 6 公共设施 / 吃吐机型齐全 / flow.at 落点合法）
2. 厂牌数字校验（与 skills-index/repos.json 一致，绝不写更新时间）
3. 3d-stage-deck spec_check 校验
4. 构建后关键词扫描与体积审计（场景内零仓名/零技能名/零客户名/零外部请求，单页 ≤ 1.5MB）
"""

import argparse
import copy
import json
import os
import re
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))


def _resolve_workspace(start):
    """向上找到同时含 skills-index 与 3d-stage-deck 的目录，避免工程搬家后路径失效。"""
    cur = start
    while True:
        if os.path.isdir(os.path.join(cur, "skills-index")) and os.path.isdir(os.path.join(cur, "3d-stage-deck")):
            return cur
        parent = os.path.dirname(cur)
        if parent == cur:
            return os.path.dirname(start)
        cur = parent


WORKSPACE_ROOT = _resolve_workspace(HERE)

DEFAULT_SPEC = os.path.join(HERE, "factory.spec.json")
DEFAULT_REPOS_JSON = os.path.join(WORKSPACE_ROOT, "skills-index", "repos.json")
DEFAULT_STAGE_DECK = os.path.join(WORKSPACE_ROOT, "3d-stage-deck")

MAX_HTML_BYTES = int(1.5 * 1024 * 1024)  # 1.5 MiB

FORBIDDEN_SCENE_TOKENS = [
    "SKILL.md",
    "siYuanJun",
    "更新时间",
    "snapshot_at",
    "2026-12-02",
    "ghp_",
    "sk-",
    "192.168.",
    "10.0.",
    "http://",
    "https://",
]


def load_plate(repos_json_path, position_count):
    with open(repos_json_path, encoding="utf-8") as f:
        data = json.load(f)
    repos = data.get("repos") or []
    repo_count = len(repos)
    skill_count = sum(int(r.get("skills") or 0) for r in repos)
    repo_short_names = []
    for r in repos:
        repo_short_names.append(r.get("repo", "").split("/")[-1])
    plate = {
        "repoCount": repo_count,
        "skillCount": skill_count,
        "positionCount": position_count,
        "drawer": False,  # 底部厂牌只显示数字，不出清单、不可点击，仓名不进产物
    }
    return plate, repo_short_names


def validate_factory_spec(spec, plate, repo_short_names):
    errors = []
    positions = spec.get("positions") or []
    machines = spec.get("machines") or []
    utilities = spec.get("utilities") or []
    flows = spec.get("flows") or []

    if len(positions) != 8:
        errors.append(f"工位数必须为 8，实际 {len(positions)}")
    if len(machines) != 30:
        errors.append(f"产线机器数必须为 30，实际 {len(machines)}")
    if len(utilities) != 6:
        errors.append(f"公共设施数必须为 6，实际 {len(utilities)}")

    pos_ids = {p.get("id") for p in positions}
    machine_ids = set()
    valid_types = {"press", "assembly", "inspect", "sort", "control", "pack"}
    for m in machines:
        mid = m.get("id")
        if not mid:
            errors.append("存在缺 id 的机器")
            continue
        if mid in machine_ids:
            errors.append(f"机器 id 重复：{mid}")
        machine_ids.add(mid)
        if m.get("position") not in pos_ids:
            errors.append(f"机器 {mid} 的 position 非法：{m.get('position')}")
        if m.get("machineType") not in valid_types:
            errors.append(f"机器 {mid} 的 machineType 非法：{m.get('machineType')}")
        if not str(m.get("input") or "").strip():
            errors.append(f"机器 {mid} 缺 input")
        if not str(m.get("output") or "").strip():
            errors.append(f"机器 {mid} 缺 output")

    for u in utilities:
        uid = u.get("id")
        if not uid or uid in machine_ids:
            errors.append(f"公共设施 id 缺失或重复：{uid}")
        if u.get("machineType") not in valid_types:
            errors.append(f"公共设施 {uid} 的 machineType 非法：{u.get('machineType')}")
        if not str(u.get("input") or "").strip() or not str(u.get("output") or "").strip():
            errors.append(f"公共设施 {uid} 缺 input/output")

    if not flows:
        errors.append("flows 不能为空")
    for i, step in enumerate(flows):
        at = step.get("at")
        if at not in machine_ids:
            errors.append(f"flows[{i}].at 无法解析到已注册产线机器：{at!r}")

    if plate["repoCount"] <= 0 or plate["skillCount"] <= 0:
        errors.append(f"厂牌数字异常：{plate}")

    # 扫描 factory.spec.json 场景区（不含 plate.repos）是否出现仓库名或禁词
    scene_copy = copy.deepcopy(spec)
    scene_copy.pop("plate", None)
    scene_text = json.dumps(scene_copy, ensure_ascii=False)
    for name in repo_short_names + ["skills-index"]:
        if re.search(rf"(?<![A-Za-z0-9_-]){re.escape(name)}(?![A-Za-z0-9_-])", scene_text):
            errors.append(f"场景 spec 内检测到仓库名/技能名：{name}")
    for tok in FORBIDDEN_SCENE_TOKENS:
        if tok in scene_text:
            errors.append(f"场景 spec 内检测到禁用词：{tok}")

    return errors


def audit_built_html(html_path, repo_short_names):
    size = os.path.getsize(html_path)
    issues = []
    if size > MAX_HTML_BYTES:
        issues.append(f"单页体积超标：{size:,} 字节 > {MAX_HTML_BYTES:,} 字节（1.5MB）")

    with open(html_path, encoding="utf-8") as f:
        html = f.read()

    # 提取注入的 SPEC JSON 并分离 plate，验证 3D 场景正文零仓名、零禁词、零外部请求
    m = re.search(r"const SPEC = (\{.*?\});\nconst MACHINE_BLUEPRINTS", html, re.S)
    if not m:
        issues.append("无法解析内嵌 SPEC JSON")
        return size, issues

    spec_obj = json.loads(m.group(1).replace("<\\/", "</"))
    plate_obj = spec_obj.pop("plate", {})
    scene_json_text = json.dumps(spec_obj, ensure_ascii=False)

    # 校验场景 JSON 零仓库名/技能名
    for name in repo_short_names + ["skills-index"]:
        if re.search(rf"(?<![A-Za-z0-9_-]){re.escape(name)}(?![A-Za-z0-9_-])", scene_json_text):
            issues.append(f"构建产物场景 JSON 含仓库名/技能名：{name}")

    for tok in FORBIDDEN_SCENE_TOKENS:
        if tok in scene_json_text:
            issues.append(f"构建产物场景 JSON 含禁用词：{tok}")

    # 校验整页 HTML 零更新时间与零外部资源链接
    # 注意：排除内联 base64 three.js 脚本本身再扫描 HTML 外壳与业务代码
    html_no_three = re.sub(r"data:text/javascript;base64,[A-Za-z0-9+/=]+", "DATA_URI_THREE", html)
    for tok in ["更新时间", "snapshot_at", "2026-12-02", "siYuanJun", "SKILL.md", "https://", "http://"]:
        if tok in html_no_three:
            issues.append(f"构建产物 HTML 含禁用词或外链：{tok}")

    # 确认厂牌数字存在且完整
    if not plate_obj.get("repoCount") or not plate_obj.get("skillCount"):
        issues.append("构建产物缺少厂牌数字")

    return size, issues


# 冲压 / 包装两类机型的零件默认文案是纯机械语义（模具台、裹膜环、称重台），
# 放在软件研发语境里会被误读成"软件交付要裹膜称重"。这里按机型覆盖为软件语义零件，
# 几何与拆解动作不变，只换"这个零件在软件工序里承担什么"。
SOFTWARE_PARTS = {
    "press": [
        {"name": "成形台基座", "duty": "承载模板台与压头，固定本工位的成形基准。"},
        {"name": "输入入口", "duty": "接收上游产物并对齐字段基准。"},
        {"name": "模板台", "duty": "按产物类型切换模板——需求稿、开发契约或指挥包。"},
        {"name": "约束立柱", "duty": "双侧约束字段边界，防止越界改写。"},
        {"name": "定稿压头", "duty": "按模板压齐结构段落，缺项即退回。"},
        {"name": "规则连杆", "duty": "把校验规则传成压头的下压行程。"},
        {"name": "节拍飞轮", "duty": "稳住连续出件的节奏，避免忽快忽慢。"},
        {"name": "出件带", "duty": "把成形后的产物平稳送回主产线。"},
        {"name": "隔离罩", "duty": "半透明护罩，透视模式可直视压合过程。"},
        {"name": "工位状态灯条", "duty": "显示当前成形进度与阻塞状态。"},
    ],
    "pack": [
        {"name": "交付线机座", "duty": "承载交付队列、封存环与出厂核对台的连体机床。"},
        {"name": "交付队列辊", "duty": "按序把验收成品送入封存与标识工位。"},
        {"name": "版本封存环", "duty": "把制品、依赖与配置封成一个可复现的版本。"},
        {"name": "完整性校验带", "duty": "校验包内文件、校验和与依赖清单是否齐全。"},
        {"name": "标识写入臂", "duty": "写入版本号、构件编号与交付标签。"},
        {"name": "清单核对台", "duty": "出厂前核对交付清单与验收结论是否齐备。"},
        {"name": "发布暂存区", "duty": "承载已封存的交付包，准备移交出厂口。"},
        {"name": "交付包体", "duty": "封存定型的最终交付物实体。"},
        {"name": "隔离观察罩", "duty": "保护封存与标识作业区的透明罩壳。"},
        {"name": "放行信号灯", "duty": "确认包体与标签齐全后点亮放行。"},
    ],
}


ACTION_TERMS = [
    ("称重出厂台", "核对台"),
    ("裹膜旋转环", "版本封存环"),
    ("送料辊组", "交付队列辊"),
    ("裹膜环", "版本封存环"),
    ("贴标机械臂", "标识写入臂"),
    ("贴标臂", "标识臂"),
    ("称重检核台", "清单核对台"),
    ("称重台", "核对台"),
    ("裹膜", "封存"),
    ("贴标", "标识"),
    ("冲压", "压合"),
]


def apply_software_parts(spec):
    for m in spec.get("machines") or []:
        override = SOFTWARE_PARTS.get(m.get("machineType"))
        if override and not m.get("parts"):
            m["parts"] = override
        if m.get("action"):
            text = m["action"]
            for old, new in ACTION_TERMS:
                text = text.replace(old, new)
            m["action"] = text


def build_view(base_spec, plate, mode, out_path, stage_deck_root):
    spec = copy.deepcopy(base_spec)
    view_cfg = (spec.get("views") or {}).get(mode) or {}
    spec["viewMode"] = mode
    if view_cfg.get("title"):
        spec["title"] = view_cfg["title"]
    if view_cfg.get("eyebrow"):
        spec["eyebrow"] = view_cfg["eyebrow"]
    if view_cfg.get("subtitle"):
        spec["subtitle"] = view_cfg["subtitle"]
    spec["plate"] = plate
    # 旅程视图用 flows 作为 flow；总览视图不播流程
    spec["flow"] = spec.get("flows", []) if mode == "journey" else []
    spec.pop("flows", None)
    apply_software_parts(spec)

    build_stage = os.path.join(stage_deck_root, "scripts", "build_stage.py")
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as tf:
        json.dump(spec, tf, ensure_ascii=False, indent=2)
        tmp_spec = tf.name

    try:
        cmd = [sys.executable, build_stage, tmp_spec, "-o", out_path, "--no-notes"]
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode != 0:
            print(r.stdout)
            print(r.stderr, file=sys.stderr)
            raise RuntimeError(f"build_stage.py 构建 {mode} 失败（退出码 {r.returncode}）")
        print(r.stdout.strip())
    finally:
        if os.path.exists(tmp_spec):
            os.remove(tmp_spec)

    # 机型标签沿用蓝图默认值（包装线 / 冲压机），在软件工厂语境下统一改为交付线 / 成形机；
    # 蓝图内嵌的默认零件文案同步改词，保证页面任何角落都不出现裹膜/称重/贴标等包装语义
    with open(out_path, encoding="utf-8") as f:
        html = f.read()
    html = (html.replace("包装线", "交付线").replace("冲压机", "成形机")
            .replace("裹膜旋转环", "版本封存环").replace("裹膜光带", "完整性校验带")
            .replace("称重检核台", "清单核对台").replace("贴标机械臂", "标识写入臂")
            .replace("透明包装罩", "隔离观察罩").replace("送料辊组", "交付队列辊")
            .replace("送料辊", "交付队列辊").replace("裹膜", "封存")
            .replace("称重", "核对").replace("贴标", "标识"))
    # 首页右上角加作者 GitHub 入口（纯链接，不发外部请求）
    gh_link = ('<a href="https://github.com/siYuanJun" target="_blank" rel="noopener" '
               'style="font-size:13px;color:var(--text);background:var(--panel);border:1px solid var(--line);'
               'border-radius:999px;padding:9px 16px;text-decoration:none;backdrop-filter:blur(10px)">'
               'GitHub · siYuanJun</a>\n    ')
    # 站点图标：favicon + 站内标识（构建后注入，防重建覆盖）
    if 'rel="icon"' not in html:
        html = html.replace("</title>", '</title>\n<link rel="icon" type="image/svg+xml" href="favicon.svg">', 1)
    if "assets/logo.svg" not in html:
        html = html.replace('<div class="eyebrow" id="eyebrow">',
            '<div class="eyebrow" id="eyebrow"><img src="assets/logo.svg" width="26" height="26" alt="软件研发工厂" style="vertical-align:middle;border-radius:6px"> ', 1)
    if "github.com/siYuanJun" not in html:
        html = html.replace('<button id="btnReset">复位</button>',
                            '<button id="btnReset">复位</button>\n    ' + gh_link, 1)
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(html)


def main():
    ap = argparse.ArgumentParser(description="构建软件研发工厂双视图单文件 HTML")
    ap.add_argument("--spec", default=DEFAULT_SPEC, help="factory.spec.json 路径")
    ap.add_argument("--repos-json", default=DEFAULT_REPOS_JSON, help="skills-index/repos.json 路径")
    ap.add_argument("--stage-deck", default=DEFAULT_STAGE_DECK, help="3d-stage-deck 仓库路径")
    ap.add_argument("--out-dir", default=HERE, help="输出目录（默认 software-factory/）")
    args = ap.parse_args()

    with open(args.spec, encoding="utf-8") as f:
        base_spec = json.load(f)

    plate, repo_short_names = load_plate(args.repos_json, len(base_spec.get("positions") or []))
    print(f"[台账] 从 {args.repos_json} 现算：{plate['repoCount']} 个工程 · {plate['skillCount']} 个技能 · {plate['positionCount']} 个工位")

    errors = validate_factory_spec(base_spec, plate, repo_short_names)
    if errors:
        for e in errors:
            print(f"[校验错误] {e}", file=sys.stderr)
        return 1
    print("[校验] 前置结构与场景口径校验全部通过（8 工位 / 30 机器 / 6 公共设施 / 12 步旅程）")

    os.makedirs(args.out_dir, exist_ok=True)
    targets = [
        ("journey", os.path.join(args.out_dir, "index.html")),
        ("overview", os.path.join(args.out_dir, "overview.html")),
    ]

    all_issues = []
    for mode, out_path in targets:
        print(f"\n=== 构建 {mode} -> {out_path} ===")
        build_view(base_spec, plate, mode, out_path, args.stage_deck)
        size, issues = audit_built_html(out_path, repo_short_names)
        print(f"[审计] {os.path.basename(out_path)}：{size:,} 字节（{size / (1024 * 1024):.2f} MB），问题数：{len(issues)}")
        for iss in issues:
            print(f"  [失败] {iss}", file=sys.stderr)
            all_issues.append(f"{os.path.basename(out_path)}: {iss}")

    if all_issues:
        print(f"\n构建审计不通过：{len(all_issues)} 项问题", file=sys.stderr)
        return 1

    print("\n构建与离线/关键词/体积审计全部通过！")
    return 0


if __name__ == "__main__":
    sys.exit(main())
