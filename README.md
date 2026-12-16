# Nanbeige ARM 双 NUMA 诊断 v1.1.0

**排查异常时请停用 v1.0.0 的压测。** 在服务器稳定后先运行只读检查，保留已有结果。若仍有异常负载或重启，暂缓所有性能测试。工具不联网，不需要 root、pip、模型或 numactl。适用于 Linux 和 Python 3.8 及以上版本。

## 先检查上次运行

只需下载 [独立脚本 nb_check.py](https://github.com/huanghaozi/nanbeige-numa-bench/releases/download/v1.1.0/nb_check.py)，在服务器运行

~~~sh
python3 -B nb_check.py
~~~

第一行会显示 **INSPECT ONLY**。脚本只在终端输出，不启动子进程、不加载权重、不生成报告文件。截图这一屏即可。保留原终端最后几行报错，例如 Killed、Illegal instruction、Segmentation fault。请注明是测试进程退出、SSH 断开，还是整机失去响应或重启。

- 默认查找 `/storage/tmp` 或 `NB_OUT`。旧版曾指定输出位置时，运行 `python3 -B nb_check.py /实际输出目录`。可指定某次 nb-n2- 开头的结果目录。自动查找最多检查 2048 个目录项，只选当前用户的结果。
- 读系统当前可见的内存余量、CPU 配额、运行时长、负载、PSI 压力和累计 OOM 计数。问号表示未知或未发现有限配额。重启、容器重建、其他进程及当前登录会话所属控制组都可能影响这些读数。累计计数和当前余量不能单独证明上次发生了什么。
- 脚本只读日志末尾 32 KiB，跳过未写完的行。last saved 是最后保存的用例，recent error 是末尾可见的最近错误。v1.0.0 在用例结束后才记日志，无法据此认定崩溃点。新版在启动子进程前先记录 current.json。异常断电仍可能使最后一次写入丢失。

## 可选轻测

待运行环境稳定、故障原因已评估且有空闲资源时，才考虑轻测。请将 [Linux AArch64 离线包](https://github.com/huanghaozi/nanbeige-numa-bench/releases/download/v1.1.0/nanbeige-numa-v1.1.0-linux-aarch64.tar.gz) 和 [校验文件](https://github.com/huanghaozi/nanbeige-numa-bench/releases/download/v1.1.0/nanbeige-numa-v1.1.0-linux-aarch64.tar.gz.sha256) 放在一起。GitHub 的 Source code 包不含静态程序。使用新目录，避免误用旧的 run.sh。

~~~sh
sha256sum -c nanbeige-numa-v1.1.0-linux-aarch64.tar.gz.sha256
tar -xzf nanbeige-numa-v1.1.0-linux-aarch64.tar.gz
cd nanbeige-numa-v1.1.0-linux-aarch64
sh run.sh
~~~

| 命令 | 负载和用途 |
|---|---|
| `sh run.sh` 或 `sh run.sh inspect` | 默认只读。新版的 quick 和 deep 也只做检查 |
| `sh run.sh smoke` | 单工作线程，必要的内核自检和两个微型矩阵用例，仅验证兼容性 |
| `sh run.sh lite` | 单工作线程，分时测同节点和跨节点首触、小算子和两层缩小版 FFN |
| `sh run.sh lite --threads 2` | 显式允许总共两个工作线程，增加同步、分片、串行和双流流水线。配额或节点 CPU 不足时降为一个 |

可以用 `--nodes 0,1` 指定节点。只选择当前进程允许的逻辑 CPU 和内存节点，单节点环境跳过跨节点用例。测试时可按 Ctrl+C 停止。遇到 STOPPED 保留已有结果，勿循环重试。

### 限制和停止条件

- 已移除深测、大词表、长 KV、外部模型基准和真实权重加载。各子进程串行启动。同一安装目录下的测试使用非阻塞文件锁。不会更改系统配置、频率、缓存或其他进程的亲和性。
- 工作进程最多 2 个计算线程。每个用例的分配器限制为合计 8 MiB 测试缓冲区，包含按页向上取整的空间。轻测顺序读取 4 MiB，随机依赖访问 1 MiB。Python 解释器、程序、栈和保护页等另占空间。运行器将本地子进程的虚拟地址空间限制到最多 32 MiB。以上数字均非整套工具的 RSS 保证。
- 调低自身调度优先级。每个子进程之后至少暂停 150 ms，较慢用例按 CPU 时间增加暂停，直到达到整轮时限。同步采用 pthread 屏障，去掉了应用层忙等。每项先预热，按约 0.5 ms 的目标校准，再测 3 组。单次运算可能超过该目标。
- 每个子进程设 2 秒超时和 1 CPU 秒限制，禁止生成 core。整轮从调度开始按 20 秒墙钟和 1.5 秒累计 CPU 时间控制。后者在启动前和整轮结束时检查，可能多出最后一个用例的消耗。报告写入和压缩另计。
- 每次启动前检查宿主机和可见 cgroup v1/v2。可见内存余量不足 256 MiB、路径无法解析、CPU 配额低于 1 核、系统负载过高、内存或 CPU 的 PSI some avg10 分别达到 1% 或 20% 时停止。观察到 OOM、控制组内存事件或 CPU 限流计数增加，或发生超时、异常退出、数值不一致时也停止。采样无法预知突发负载或宿主机故障。

## 报告

默认写入 `/storage/tmp/nb-n2-日期-进程号`。若目录不可写，可在运行前设置 `export NB_OUT="$HOME/nb-results"`。也可指定 `--out`，查看时将 NB_OUT 设为同一个父目录。只读模式不创建新结果。用 `sh show.sh 01` 查看最近一次测试，用 `sh show.sh 02 03 04 05` 查看细节。

| 页 | 内容与解读 |
|---|---|
| 01 | 是否完成、停止原因、进度、CPU 时间、内存、页位置和抖动告警 |
| 02 | A@B 表示线程在 A，内存先在 B 写入。小数组可能命中缓存，无法据此估算持续 DRAM 带宽。ping 是包含两次复制、阻塞同步和调度的往返耗时。0 字节为同步对照。12 与 96 KiB 对应 3072 维 FP32 的 1 与 8 个位置。与旧版忙等测量口径不同 |
| 03 | 各算子耗时中位数，单位微秒，按可用性对比 NEON DOT、SVE2、固定 128 位 SVE2、I8MM 和 SVE I8MM。UP 和 DOWN 保留输入宽度、缩小输出。KQ 仅测 128 个位置的 INT8 打分。RMS 不含可学习比例 |
| 04 | 两层 FFN 使用 3072×256 的缩小形状和对应批量下 UP 实测最快的实现。solo 单线程，split 按输出分片，serial 两阶段串行，pipe 两条独立流交替执行。AA 为同节点，AB 跨节点。流水线的稳态间隔只反映多请求吞吐 |
| 05 | 资源前后快照和各实现的自检结果 |

每个内核先与标量参考比较整数结果，RMS 绝对误差要求小于 0.0001。矩阵、KQ、FFN 首轮输出按形状比较摘要。用 /proc/self/numa_maps 抽查已记录数据页。page? 表示位置未知，page! 表示目标节点比例低于 95%，jitter 表示 MAD 达到中位数的 10%。优先排查这些标记，再看耗时差异。短样本只用于筛选后续优化方向。

结果目录有离线 report.html、raw.csv、system.json、current.json 和已写入的 cases.jsonl。成功时另存同名 tar.gz，中断时只保留现场。报告采用合成数据，B8 表示同时计算 8 个位置。无法由此推算真实 tok/s、草稿接受率、长上下文复读率或整模型内存。

## 开发复核

原生 Linux ARM64 可用支持所需扩展的 GCC 或 Clang 运行 `bash build.sh`。静态交叉构建使用 `python3 build_static.py /path/to/zig`，测试版本 Zig 0.14.1。用 `python3 release.py` 打包。源码仓库不含可执行文件、模型或测试结果。

在开发机运行 `python3 -B tests/check.py` 检查保护逻辑。另可通过 `--qemu limits`、`--qemu matrix`、`--qemu ffn` 分段验证静态程序，需要 qemu-aarch64 支持 neoverse-n2 和 4 个可见逻辑 CPU。仿真器使用自己的地址空间，模拟拓扑仅用于程序和数值检查。
