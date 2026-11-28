# 托管签发密钥的管理组切换

员工身份凭据签发管理组和各托管分区的合成状态。相关标识为演练用的公开引用。

## 数据接口

各来源用 UTF-8 的 JSON 数组交付，各文件保留来源自己的标识。索引给出各路资料的归属。逗号连接的字段表示同一记录中的多项取值，`null` 表示来源没有提供相应信息。时间字段采用索引所列起点后的分钟数；事件先后按相关来源给出的时刻理解，数组位置仅用于陈列。所有人员、机构和业务编号仅供本地演练。
字段名用原系统的英文约定。请求状态以各端交付的原始记录为准，包含证据引用的字段并非可用凭据。

| 文件 | 来源 | 约定 |
| --- | --- | --- |
| `groups.json` | 身份管理部门 | signer 为保持稳定的签发身份，threshold 为最低不同管理人数。 |
| `holdings.json` | 托管设备和管理人目录 | 同一 custodian 可能关联多个不同介质；share 只为编号。 |
| `witnesses.json` | 管理人证明方 | 用核实的实际人员与本次请求编号识别一份认可。 |
| `issuance.json` | 仓库身份管理端 | 请求先由其分区办理，目的绑定到将签发的人员身份。 |
| `vault_receipts.json` | 托管方 | 切换、签发、永久销毁的回执各自核实原分区和调用；credential 为公开引用。 |
| `lifecycle_requests.json` | 托管管理台 | 实际激活或销毁由托管回执证实，requested 只表示提交时间。 |

## 本地运行

使用 Python 3.11 标准库。启动只读资料服务后可查看各来源当前准备好的输入文件：

```sh
python3 -m http.server 8765 --bind 127.0.0.1 --directory feeds
```

资料目录为 `http://127.0.0.1:8765/index.json`。

```sh
python3 -m unittest discover -s tests -v
```

测试核对演练资料的字段、索引及来源间的引用。

## 值班视图

`escrow_admin` 在本地资料之上给出只读判断，不签发凭证、不接触托管私钥或实际份额，也不改写 `feeds/`。默认按全部记录的最新时刻评估，`--at` 可回到某一分钟复核当时的状态。

```sh
# 每个分区由哪个组签发、是否还缺条件、新组能否接手
python3 -m escrow_admin partitions
python3 -m escrow_admin --at 38 partitions north
python3 -m escrow_admin readiness north --target gr-n2

# 发证请求、已收到的凭证、当前人手与介质
python3 -m escrow_admin requests
python3 -m escrow_admin requests fs-2
python3 -m escrow_admin credentials
python3 -m escrow_admin credentials cred-11
python3 -m escrow_admin holders --partition north

# 销毁许可与托管实际结果
python3 -m escrow_admin destruction
python3 -m escrow_admin --at 50 destruction de-n

# 需要查托管回执或原签发方举证的事项
python3 -m escrow_admin review
```

同一组判断也可经只读 HTTP 接口取得（`python3 -m escrow_admin.api --feeds feeds --port 8787`）：

| 路径 | 内容 |
| --- | --- |
| `/partitions`、`/partitions/{分区}` | 分区可用状态与接管条件 |
| `/partitions/{分区}/readiness?target={组}` | 目标组能否接管 |
| `/requests`、`/requests/{请求}` | 发证请求结果 |
| `/credentials`、`/credentials/{凭证}` | 凭证是否可进入可用名单 |
| `/holders?partition={分区}` | 当前各人持有，按人去重 |
| `/destruction`、`/destruction/{生命周期请求}` | 销毁许可与托管结果 |
| `/review` | 待查事项及其所需证据 |

所有接口接受 `?at={分钟}`。加 `--workspace var/workspace.json` 启动时，接口会连同本地已登记的操作一起评估，但接口本身不写入。

## 办理新的轮换、人员变更和分区发证

`rotate`、`holding`、`witness`、`issue`、`import-receipts` 把本侧操作记到独立的 `var/workspace.json`，`feeds/` 保持只读。写入前会按同一套跨来源规则校验；写入的是管理侧记录，不会变成托管回执。

```sh
# 登记一次新的轮换申请（不会立刻改变签发组，等托管 activated 回执）
# 目标组须先由身份管理部门登记在 groups.json；已被换下的旧组不能作为目标
python3 -m escrow_admin rotate north --from-group gr-n2 --to-group gr-n3 \
    --signer issuer-main --requested 70

# 按分区登记发证请求，目的绑定到将签发的人员身份
python3 -m escrow_admin issue --partition north --organization stock-a \
    --subject employee-11 --requested 71

# 人员或介质变化：同一 share 的新观测覆盖旧状态；改派后原持有人不再计入
python3 -m escrow_admin holding --group gr-n2 --custodian u11 --share s24 \
    --medium chip-24 --status confirmed --observed 72
python3 -m escrow_admin holding --group gr-n2 --custodian u9 --share s21 \
    --medium chip-21 --status lost --observed 73

# 一位管理人对自己已核实身份与本次请求的认可
python3 -m escrow_admin witness --custodian u11 --group gr-n2 \
    --holding hs-w-1 --request fs-w-1 --verified-at 74

# 导入托管方导出的回执文件（只导入，不代为签发或销毁）
python3 -m escrow_admin import-receipts exports/vault_receipts.json
```

`rotate` 只接受从当前仍在服务的组出发；已被换下的旧组不能直接再作为目标。人员报失、份额失效的观测一登记，该份额立即停止授权后续签发，其他有效组和仍满足法定人数的分区照常服务。

## 判断口径

* 法定人数按**不同的人**计。同一人持有多块已登记介质只算一次；同一份额的后续观测覆盖先前观测，`lost` 之后不再授权。
* 认可按**本次请求**与所在组分别计算，不把两组已积累的认可相加；跨组凑数会得到 `MIXED_GROUP_EVIDENCE`。
* 组别是时间相关的：托管回执 `activated` 在 `occurred` 时刻生效，`received` 只决定何时可见。管理台的 `activate` 提交不等于切换；`ready`、`unknown` 都不改变当前签发组。
* 切换生效前提交的请求仍留在原组，不转投新组；其结果由原签发方举证（`HELD_ACROSS_SWITCH`）。若原组未出结果、新组却签出了该请求的凭证，则为 `REPLAYED_ON_SUCCESSOR_GROUP`。
* 凭证按**实际签发时刻**核对当时的分区有效组与法定人数。签发时法定人数不足的，即使请求早已排队，凭证也进入隔离（`QUORUM_SHORT_AT_SIGNING`）。
* 已发出凭证的身份（signer、机构、用途、subject）不因换组而改变。
* 销毁许可以新组已被回执证实、旧请求去向可查、新组仍可工作为前提；管理台请求本身不是销毁证明，未知结果停在复核。
* 各分区独立判断，未确认已切换的分区不借用另一分区的结论。

