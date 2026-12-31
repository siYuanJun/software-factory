# 软件研发工厂

把「一句话想法 → 可验收交付物」做成一条可点开的 3D 产线：8 个工位、30 台产线机器、6 台公共设施、12 步订单旅程。

在线看 3D 工厂：https://siyuanjun.github.io/software-factory/

作者 GitHub：https://github.com/siYuanJun

## 这是什么

- 订单旅程视图 `index.html`：按 12 步走完整条产线，点任意机器看内部拆解。
- 全厂总览视图 `overview.html`：俯视全厂，按工位分区看机器与旁路设施。

两个页面都是单文件、内联 three.js、断网可开，体积各约 1.0 MB。

## 结构

| 文件 | 作用 |
|---|---|
| `factory.spec.json` | 唯一数据源：工位、机器、公共设施、流程、每台的 10 条结构与说明 |
| `build.py` | 构建器：读 spec + `skills-index/repos.json`，调用 `3d-stage-deck` 出两个 HTML，构建后做关键词与体积审计 |
| `index.html` / `overview.html` | 构建产物，可直接双击打开 |

## 构建

```bash
python3 build.py
```

构建器会向上查找同时含 `skills-index` 与 `3d-stage-deck` 的目录作为工作区根，找不到时用同级目录；也可以显式传参：

```bash
python3 build.py --repos-json /path/to/skills-index/repos.json --stage-deck /path/to/3d-stage-deck
```

构建后自动校验：8 工位 / 30 机器 / 6 公共设施 / 流程落点合法 / 场景内零仓库名与零技能名 / 单页 ≤ 1.5 MB。

## 展示口径

- 每台机器的零件名与职责，逐台取自对应工程的真实阶段、闸门与契约，不用机型模板。
- 页面内零仓库名、零技能名、零客户名、零更新时间。
- 底部厂牌只报规模数字，不提供可展开的仓库清单。

## 可见性

本仓库为私有仓库，暂不对外开放；公开作品集只保留入口卡片与预览图，不提供跳转。
