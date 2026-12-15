# Nanbeige ARM 双 NUMA 诊断

面向 Linux AArch64 的 CPU 推理算子与双节点诊断工具。针对 Nanbeige4.3-3B 的矩阵尺寸和一次验证 8 个位置的路径，分别测指令集、内存放置、线程同步、两级串行和两请求流水线。默认不需要模型、root 权限、numactl、pip 或服务器联网。工具不会改系统配置、清页缓存、设置频率或上传数据。

## 在服务器上运行

下载 [Linux AArch64 离线包](https://github.com/huanghaozi/nanbeige-numa-bench/releases/download/v1.0.0/nanbeige-numa-v1.0.0-linux-aarch64.tar.gz) 和 [SHA-256 校验文件](https://github.com/huanghaozi/nanbeige-numa-bench/releases/download/v1.0.0/nanbeige-numa-v1.0.0-linux-aarch64.tar.gz.sha256)。GitHub 自动生成的 Source code 不包含可执行程序。将两个文件放进服务器的同一个可执行目录，进入该目录运行下面的命令。

~~~sh
sha256sum -c nanbeige-numa-v1.0.0-linux-aarch64.tar.gz.sha256
tar -xzf nanbeige-numa-v1.0.0-linux-aarch64.tar.gz
cd nanbeige-numa-v1.0.0-linux-aarch64
sh run.sh deep
~~~

需要 Python 3.8+ 标准库和 Linux AArch64 主机。压缩包内置静态 musl 二进制文件。默认将结果写进 /storage/tmp/nb-n2-日期-进程号，每次新建目录并生成同名 tar.gz。目录不可写时可先执行 `export NB_OUT="$HOME/nb-results"`，再运行脚本和查看命令。支持 `--out` 自定义输出目录。运行时保持机器空闲，最好避开其他耗 CPU 和内存带宽的作业。

| 模式 | 指令 | 用途 |
|---|---|---|
| 连通性 | `sh run.sh smoke` | 小矩阵和短采样，检查兼容性、绑核和报告功能。不可用于性能判断 |
| 初测 | `sh run.sh quick` | 5 次分组计时，1 和 8 位置，单轮打乱顺序 |
| 深测 | `sh run.sh deep` | 推荐。每项 7 次分组计时，第二轮反序。增加 2、4 位置、完整词表尺寸、更多分片和 32K KQ 测试 |

- 双节点各 16 个可用 CPU、128 位 SVE、五种内核均可用时，深测共 632 个子进程用例，逐项运行。会占满所选 CPU 一段时间。单项最长允许 180 秒，预热、数据准备和进程启动不计入内核时间。深测单次最大缓冲通常为 512 MiB，低可用内存时会缩小读阵列。建议留出 1 GiB 空闲内存。可选模型基准另计。
- 自动按当前进程允许的 CPU、可用内存节点和 sysfs 选取节点，每节点最多 16 个逻辑 CPU。可用 `sh run.sh deep --nodes 0,1 --threads 8` 指定每节点上限。大于 1 的奇数向下取偶数。线程数指逻辑 CPU，若有 SMT，先检查 06 页。仅有一个可见节点时跳过跨节点项目，禁止把缺失结果解释为无损耗。
- 每阶段落盘，单项失败保留错误和已有结果。Ctrl+C 会尝试整理部分报告。机器指令或计时用例失败会返回非零并标注。若二进制无法启动，请检查架构、执行权限和挂载点 noexec。若启动即报绑核错误，请查看容器的 CPU 亲和性限制。

## 截图或传回数据

运行结束时自动打印 01。可以用下列命令逐屏查看最近一次结果，终端建议至少 90 列。HTML 可复制回电脑离线打开，不依赖网络。为了查清跨节点损耗，推荐先给出 **01、02、03、05**。若只方便发一张，先给 01。

~~~sh
sh show.sh 01
sh show.sh 02
sh show.sh 03
sh show.sh 04
sh show.sh 05
sh show.sh 06
sh show.sh 07
~~~

| 页码 | 内容 | 分析重点 |
|---|---|---|
| 01 | 总览、实际可用 ISA、校验、页位置和抖动 | 先看顶部告警 |
| 02 | 读带宽、随机依赖访问、同步屏障和双向传递 | 同节点 AA、BB 对比跨节点 AB、BA |
| 03 | 各矩阵与算子耗时，单位微秒 | 按算子和位置数选择内核。长页可分两张截图 |
| 04 | UP 矩阵线程数扫描 | 先比 16 与 8+8，再看 16+16 |
| 05 | 两层 FFN 串行、并行分片、双请求流水线 | 串行比较 serial-AA 和 serial-equal。pipe 只说明吞吐 |
| 06 | CPU ID、配额、虚拟机 steal、校验和抖动 | 主机争抢、调度和计时噪声 |
| 07 | 深测的其他矩阵分片收益 | 哪些矩阵值得用两节点 |

结果包括 report.html、01 至 06/07 文本页、system.json、raw.csv 和 cases.jsonl。CSV 包含按数据摘要复查后的有效标记，JSONL 为逐次原始记录。回传完整结果包便于复算。仅收集运行所需的拓扑、统计和摘要，无机器名、完整环境变量、模型内容或模型路径。报告在本地，提供给他人前可自行查看。

## 可选真实权重与整模型对照

基础测试用固定种子的合成数据。若已持有对应的 Nanbeige G256 文件，可选以下方式。不要将普通 Q4_K_M、常规独立缩放的 Q4_0 或其他模型当成 G256。

~~~sh
sh run.sh deep --g256 /path/to/Nanbeige4.3-3B-local-G256.gguf
~~~

只读解析 GGUF，检查每 8 个 Q4_0 块是否共用同一比例。选第 0 层 K、Q、O、UP、DOWN，第 0 和第 1 层 FFN 的 gate/up/down。分组缩放或布局不符会拒绝相应用例。预先打包，读盘不计时。激活与 KV 使用合成数据，HEAD、DRAFT 和热缓存仍用合成矩阵。CSV 中 source 标明来源。不会下载或重新分发模型。

如果本机另有支持模型的 CPU 版 llama-bench 和 GGUF，可加独立的标准单步解码对照。请提供可信的本地可执行程序。此项会加载完整模型，需要额外内存。

~~~sh
sh run.sh quick --llama-bench /path/to/llama-bench --model /path/to/model.gguf
~~~

外部程序使用 CPU 掩码、-ngl 0、tg64、3 轮，提取 JSON 平均值。外部实现可能自行改变线程亲和性。该对照未强制内存策略，不能解释为 Flat8、DFlash2 或真实聊天速度。若不兼容，在 05 页标记错误，不影响微基准。

## 怎样读结果

- A、B 是选中的两个节点。A@B 表示计算线程在 A，数据由 B 首次写入。equal 平分与 A 相同的总线程数。double 使用两组完整线程。all-A 为跨节点计算且页集中于 A。stripe 对独立匿名内存逐页交错首触。分片默认由各自节点首触，辅助缓冲区不在主权重驻留率中。
- 未使用需要特权的内存迁移。每个工作线程绑定独立 CPU 并回读验证。前后通过 /proc/self/numa_maps 核对独立映射的页数，缺失标为未知。偏离预期超过 5% 会告警。虚拟机中的节点只代表来宾可见拓扑，宿主机仍可能有额外映射、迁移或共享。
- READ 为顺序读取求和，GB/s 为逻辑字节每秒。CHASE 是打乱的单链 64 字节步幅，计每次依赖加载。PING 用两个固定线程和原子应答传递热缓冲区，测 0 字节同步及两次有效载荷拷贝的完整 RTT。12 KiB 和 96 KiB 对应 3072 维 FP32 的 1 和 8 个位置，336 KiB 对应 10752 维的 8 个位置。RTT 包含缓存一致性、调度和同步成本，不能直接当作内存条带宽或单向延迟。
- MAT 采用 8×256 交错的有符号四位权重、FP16 分组比例和 Q8 输入。测量包含解包、整数点积、分组缩放和输出写回。neon 为 DOTPROD，sve2 为 SVE2 目标的可变向量长度实现，主要用 SVE 点积，s128 为独立的固定 128 位 SVE2 归约。i8mm 是 NEON SMMLA，svmm 是 128 位 SVE-I8MM。通过 HWCAP 和实际线程 VL 选择。B1 没有矩阵乘指令候选。这里测的是具体代码与编译器生成的指令组合。
- KQ 只测 48 查询头、8 KV 头、128 维的 INT8 打分，未包含 softmax 和 PV。RMS 是不含可学习比例的 FP32 归一化。HEAD 是完整输出矩阵尺寸的合成压力测试，不等于经过词表预筛选后的开销。
- FFN 以 UP 优胜内核为统一对照，每次完成两层 gate/up、SiLU、量化、down 和残差。各端实际读写中间激活。equal 和 double 为按输出行分片。serial-AA 同节点两组各用一半线程，serial-equal 改为每节点一组，serial-double 每组使用完整线程。串行路径另一组忙等。pipe 让两个独立流交替进入两级，预先填充，测稳态完成间隔。单个流仍需两个阶段。用 AA 对照分离迁移开销时，仍可能包含缓存、频率及调度差异。
- 每项先预热、自动定循环次数。对每组耗时除以循环次数，再统计中位数和组均值 p95。MAD 超过中位数的 10%，或正反两轮中位数差异超过 20%，会标记 JITTER。小差距建议复测。CPU steal 是来宾整体统计，cgroup 限流读取根视图，缺失标为未知。
- 每个可用内核先做独立标量对照。Q4 整数结果和 KQ 必须精确一致，RMS 绝对误差小于 0.0001。矩阵、KQ 和 FFN 首轮输出按形状跨路径比对摘要，不一致则整组取消排名。速度按已通过的用例汇总，页位置和抖动警告仍须检查。
- 整套合成测试不运行完整语言模型。B8 代表一次计算 8 个位置，不代表接受 8 个草稿。不能用它推算实际 tok/s、正确率或复读率。

## 源码与复核

Linux ARM64 使用支持 SVE2 和 I8MM 的现代 GCC 或 Clang，运行 `bash build.sh`。交叉静态构建采用 `python3 build_static.py /path/to/zig`，测试版本为 Zig 0.14.1。可在 Linux 上运行 `python3 tests/check.py --qemu`，需要支持 neoverse-n2 的 qemu-aarch64、4 个允许的 CPU 和 Python 3.8+。可再加 `--g256` 校验本地权重。模拟拓扑只用于验证程序控制流和数值，不可发布为硬件性能。静态构建后用 `python3 release.py` 打包。源码仓库不含二进制、模型和用户结果。
