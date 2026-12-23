# Ontario Insurance Agent 与 ACO 插件方案

调研日期：2026-12-16。本文记录调研与目标方案。通用 tab 注册、独立包、模拟询价、比价器，以及辅助式真实询价渠道与保险公司覆盖率（2026-12-17）已实现；浏览器代填（每步需用户批准）已实现，尚未用真实资料跑完一次报价。运行方式与实际限制见 [独立包 README](../packages/insurance-agent/README.md)。

## 代码现状

当前代码中的可复用设施：

- `src/video_agent/web/__init__.py`：FastAPI 控制台，依赖 Actions/Studio/Orchestrator。
- `src/video_agent/web/index.html`：单文件界面，header tab 和 view 为静态声明。
- `src/video_agent/agent.py`：AgentRuntime、工具调用循环、等待用户与恢复；同一工具集组合视频和通用工具。
- `src/video_agent/toolbox.py`、`mcp_hub.py`：通用工具与 MCP 服务连接。
- `src/video_agent/skills.py`：SKILL.md 加载，不是可安装的界面插件机制。

此前没有独立的 tab 插件安装/激活协议。不能把 `general_tools()` 误当成独立 agent 插件。

## 现成项目调查

| 项目 | 已核实的能力与范围 | 本项目取舍 |
|---|---|---|
| [Quotor](https://github.com/quotor/home-auto-insurance-quotes/blob/main/SKILL.md) | Skill + MCP；元数据地区为 US-TX；车险、房险、组合询价及持牌机构交接 | 不作为安省报价源；可参考能力发现、报价状态与证据分层 |
| [QuoteBot](https://github.com/anakai3/insurance-quotebot) | 美国车险资料向导、JSON 导出，由外部浏览器 agent 填表；MIT | 可参考一次采集、多站复用的交互方式；不是安省报价引擎 |
| [Foresee](https://go-foresee.com/docs) | MCP 的估算与 live_carrier_quotes 分开；公开 schema 使用美国 ZIP/state | 未发现明确的安省支持，暂不连接或上传个人资料 |

ChatGPT 插件目录检索也未发现直接匹配加拿大车房险询价的插件。
“未发现”仅指本次检索，不能据此断言市场上不存在。

可验证的加拿大消费者入口包括 [RATESDOTCA 安省车险](https://rates.ca/insurance-quotes/auto/ontario)
和 [Ratehub 安省车险](https://www.ratehub.ca/insurance/car/ontario)。这些是询价网站，
不能据此推断存在公开、无认证、允许自动化的报价 API。
后续每个站点都需要独立验证入口、房险支持、报价完成条件、使用约束和资料接收方。

## 分层设计

建议把独立包放在 `packages/insurance-agent/`，拥有自己的 `pyproject.toml`、测试、
CLI 和本地 Web 服务；它不能 import `video_agent`，也不能要求 ComfyUI、ACO 数据库
或视频模型启动。ACO 只保留宿主适配器。

```text
ACO tab / standalone Web UI / CLI / MCP client
                      ↓
              insurance-agent API
                      ↓
        profile + quote workflow + comparison
                      ↓
       provider adapters / browser / imports
```

独立 agent 应管理资料采集、缺失信息追问、站点任务、暂停恢复、证据和比较结果。
LLM 负责解释、字段映射及网页操作建议；确定性代码负责授权判断、状态转移、金额计算
和保障可比性。仅一个 SKILL.md 无法替代这些能力。

## 通用 tab 插件协议

插件 manifest 至少包含 `schema_version`、稳定 `id`、版本、兼容宿主版本、双语名称、
UI 入口、服务地址、能力清单、权限声明、健康检查接口。安装和激活是不同状态：

```text
available → installed → enabled → disabled → uninstalled
                         ↘ unhealthy
```

- 安装先支持本地 manifest；校验版本、重复 ID、入口 URL 和权限。安装不执行任意脚本。
- 激活只注册该插件的 tab 和能力；停用撤销注册和新的任务权限，保留数据。
- 卸载默认保留数据，清除数据单独操作。
- 独立服务进程由明确的启动方式管理；不要让 manifest 任意 shell 字符串在宿主内执行。
- UI 使用受限 iframe 或受控组件；跨窗口消息校验 origin、source、请求 ID 和消息 schema。
- 不通过 iframe URL、localStorage 或广播消息传递完整个人资料。
- 本地服务绑定 loopback，验证 Host/Origin，并使用会话认证；不能把“localhost”视为免认证。
- provider 权限与 ACO 视频工具权限分离。插件异常不影响 video/general 的现有会话。
- 为旧数据与现有两个 agent 提供兼容适配，避免强行把所有历史会话迁移为保险会话。

## 安省资料与报价模型

资料必须支持多驾驶员、多车辆，以及 owner/condo/tenant 的房屋类型。记录出生日期、
安省驾照类别及取得日期、加拿大及境外驾龄、事故/索赔/违章、连续投保情况、车辆使用和
年里程。房屋侧记录地址、房型、建筑年份、面积、屋顶/水电/供暖、入住与出租情况、索赔
记录和重置价值。仅在具体提供商要求时收集更敏感字段；未知值不能默认为无事故或无索赔。

单个 quote 必须关联固定的 profile revision 和 coverage scenario，记录：

- insurer 与销售渠道（broker/aggregator/direct），避免同一承保公司重复计数；
- CAD 金额、保期、付款计划、税费、分期费、首付、报价总额是否完整；
- 生效日、采集时间、有效期、quote ID、来源网址和本地证据；
- 保障项目、限额、免赔额、附加条款、除外责任、尚未确认的条件；
- `estimate / quoted / needs_broker / declined / blocked / expired` 状态；
- 单买是否成立、绑定折扣的适用条件、需同时购买的关联报价。

比较器分别枚举独立 auto × home 的合法组合，以及提供商明确给出的 bundle。
不能从单买价格自行推算打包折扣，不能把依赖打包的车险低价与另一家房险拼接。
先检查相同资料、生效日、保障要求与报价完整度，再比较相同期间的实际应付金额。
缺少税费或保障证据的报价进入“待核实”，不进入确定的最优排序。

“最优”默认指满足用户确认的保障要求后，已取得且可比报价中的最低总成本。
另外展示保障更优但稍贵的候选和切换成本。报告必须列出已查询、未覆盖、失败和待人工
处理的渠道，不能声称取得“全网最低价”。

安省规则需要按生效日期版本化。[FSRA 的事故福利说明](https://www.fsrao.ca/consumers/auto-insurance/purchasing-your-policy/customize-your-liability-and-accident-benefits-coverage)
说明 2026-07-01 后医疗、康复和护理福利继续强制，其他事故福利变为可选；因此不同报价的
事故福利选择必须逐项比较，不能把相同“标准保障”文本当成一致。新保与续保也需分别处理。

## 报价执行与恢复

```text
draft → missing_information → ready → awaiting_consent → running
                                                     ↘ waiting_user
                                 running → completed / partial / failed
```

先列出提供商、接收方、将发送的字段及用途；保存授权范围、资料版本与时间。
取得有效授权后可连续执行该范围内的填表与报价，无需每个字段重复询问。
遇到未知事实、验证码、账户登录或额外信用查询授权时暂停，保存可恢复检查点；不绕过验证码。
购买、签署、付款和取消旧保单不属于普通询价动作。

提供商适配接口包含 `capabilities`、`required_fields`、`prepare`、`execute`、`resume`、
`normalize`。每个适配器报告自己的地区、险种、自动化成熟度与验证时间。
优先采用有正式授权的 API/MCP；其次是经验证的消费者网页；人工导入报价作为明确标注的
备用方式。没有接通的 adapter 必须报告未接入，不能用模拟报价补齐结果。

## 真实报价渠道与覆盖率（2026-12-17）

市场份额来自 FSRA 车险费率审批数据库（autorateapprovals.fsrao.ca）公开接口，
按承保公司给出 2025 年安省私家车险份额，42 家公司合计 99.55%（实测）。

| 渠道类型 | 渠道 | 覆盖依据 |
|---|---|---|
| 保险公司官网（直销） | TD、belairdirect、Desjardins、Co-operators、CAA、Allstate、Sonnet | 官网可在线报价，且 FSRA 为该公司登记的网站一致 |
| 保险公司官网（推断） | Aviva Direct、RBC Insurance | 承保公司对应关系为推断（估算） |
| 比价网站 | Ratehub（页面点名 Economical、CAA、Gore Mutual）；RATESDOTCA（拒绝自动访问，名单未知，记 0） | 公开点名，名单不完整 |
| 独立经纪人 | RIBO 持牌经纪人 | 可代理公司的上限，每家只代理一部分 |

覆盖率：9 个官网渠道已确认约 49%；加 Ratehub 点名合作公司约 57%；含推断与经纪人上限约 96%（估算）。
Intact、Aviva、Definity（Economical）的大部分份额只能经经纪人购买。
FSRA 年度报告称独立经纪人约占保费 54%（2018–2022）。安省房险没有公开的按公司份额数据。

接入方式为辅助式：根据已保存资料生成答案清单并给出官方链接，用户自己在官网填写，
再上传报价截图（本机识别金额）或手填导入。工具不代填、不提交、不投保。
LowestRates 与 RATESDOTCA 对自动访问返回 403，未作为自动化目标。

## 浏览器代填（2026-12-17）

在可见的 Chrome 窗口打开渠道官方询价页。每一页先列出网站上的问题、建议值及来源（资料 / 之前的回答 / 需要你填写），
以及下一步要点的按钮；用户批准后才输入、选择和点击。同意 / 条款 / 征信类勾选框从不预填；购买、付款、投保按钮
即使批准也拒绝；跳到渠道域名以外的页面会被拦截，需用户允许；遇到验证码、登录或“拒绝访问”时暂停。
资料里没有的问题，用户的回答按案例记住并在其他网站复用，可一键清除。运行状态、截图只在内存。

只读首页检查（未输入资料）：CAA、Co-operators、RBC、belairdirect、Sonnet 可读取并预填；Allstate、Aviva Direct
对无头浏览器返回 Access Denied；Desjardins 首页是同意步骤。尚未用真实资料完成端到端报价。

## 实施与验收顺序

1. 独立包：资料 schema、任务状态机、provider 协议、证据存储、组合比较器、CLI/API。
2. ACO：插件注册表、安装/激活/停用接口、动态 tab、Insurance 页面。
3. 用合成数据测试缺失信息、报价过期、不同保障、混合买入限制、税费未知、恢复与幂等。
4. 至少接通一个安省真实报价渠道，再接第二个独立渠道及房险；以用户授权的真实资料验证。（辅助式渠道已完成；自动填表未做。）
5. 完整报告覆盖情况与剩余人工步骤。只有真实端到端验证通过后，才宣称自动询价可用。

独立运行验收应在未安装 video-agent 的环境执行；tab 生命周期验收覆盖安装后刷新、
重启持久化、禁用后服务访问控制、异常插件隔离。保费与保障计算测试不能只镜像实现，
需要包含“打包比拆分更贵”“折扣不可跨公司拼接”等反例。

本方案不发起购买或取消操作。

## PDF 输入（2026-12-19）

资料输入和报价证据都支持 PDF（最大 25 MB，读前 20 页）：用 PDFKit 读取文字层和已填写的表单字段值，没有文字层的扫描页渲染后用 Apple Vision OCR，全部在本机完成。有密码的 PDF 会提示先去掉密码。字段提取仍按“字段名：值”规则，新增识别单独的 `Make:` / `Model:` 标签。
