# Gomoku CI League

[English](README.en.md) | 简体中文

用 Pull Request 提交五子棋程序，CI 自动安排对局并更新 Elo 排行榜。所有赛项都通过后，PR 会被自动合并。

排行榜与对局记录：<https://gomokuleague.dpdns.org>

## 赛项

| 入口文件 | 棋盘 | 规则 |
| --- | --- | --- |
| `main.py` | 15×15 | 无禁手 |
| `big.py` | 20×20 | 无禁手 |
| `renju.py` | 15×15 | Renju |
| `big_renju.py` | 20×20 | Renju |

四个赛项互相独立，可以只提交其中一个，也可以全部提交；每个赛项分别计算 Elo。

## 参与方式

1. Fork 本仓库。
2. 新建 `players/<你的 GitHub 登录名>/`，目录名必须与 PR 作者的登录名完全一致（区分大小写）。
3. 参考 `players/example-bot/main.py`，将程序写成上表中的入口文件。
4. 在本地自测（见[本地测试](#本地测试)）。
5. 向默认分支提交 PR，等待战报。PR 只应改动 `players/<你的登录名>/` 下的文件。

Draft PR 在标记为 ready for review 后才会开赛。开赛后流程如下：

- 静态校验提交内容（不会执行你的代码）；
- 按 Elo 抽取一位对手，同一个 PR 的每个赛项只抽一次，后续 push 不会换对手；
- 对每个被改动的赛项打 10 局；
- 在 PR 中回复各赛项的战报；
- 所有赛项均通过时自动 squash merge。

配额：同一 commit 最多派发 2 次；每位作者每天最多 6 次派发、最多 3 个 PR 计分。已经计分的赛项再 push 不会重复加分，所以多赛项 PR 可以只修没通过的那一项。

## 程序要求

- 单文件 Python 3，仅使用标准库；运行于固定 digest 的 `python:3.12-slim`。
- 文件不超过 64 KiB，UTF-8 编码。
- `players/<login>/` 下只能有上表中的入口文件，不能有其他文件。
- 每局都会启动新进程，不要依赖跨局状态。`stderr` 不影响胜负，但每局最后 800 个字符会随战报贴进 PR，用来调试最方便。
- 禁止导入：`ctypes`、`subprocess`、`socket`、`multiprocessing`、`shutil`、`pty`、`importlib`。
- 禁止调用：`eval`、`exec`、`compile`、`__import__`、`open`、`input`、`breakpoint`（含 `builtins.*` 形式），以及 `os.system`、`os.popen`、`os.fork`、`os.exec*`、`os.spawn*`、`os.kill`、`os.remove`、`os.unlink`、`os.rmdir`、`os.mkdir`、`os.chmod`、`os.chown`、`os.setuid`、`os.setgid`、`os.chroot`、`os.putenv`、`os.open`、`os.rename`、`os.replace`、`os.symlink`、`os.truncate`、`os.dup2`、`io.open`。`from os import system` 这类别名写法同样会被识别。
- 这份静态名单只负责把明显的逃逸工具挡在沙箱外，真正起作用的是容器本身：不要指望名单穷尽所有写法。
- 沙箱限制：无网络、只读根文件系统、非 root、无 capabilities、256 MB 内存、64 个进程、1 CPU。

## 通信协议

程序通过 stdin/stdout 与裁判交互，按行读写，UTF-8 编码，每回合一次：

```text
裁判 -> 程序   start <black|white> <size> <free|renju>
裁判 -> 程序   opening x1 y1 x2 y2 ...     # 裁判已放置的开局子，黑先；无开局时只有 opening
裁判 -> 程序   -1 -1                       # 轮到你走，且没有未见过的对手落子
裁判 -> 程序   <x> <y>                     # 对手最新一手
程序 -> 裁判   <x> <y>                     # 你的落子，从 0 开始，原点在左上
裁判 -> 程序   EOF                         # 对局结束
```

- 黑先，坐标范围为 `0..size-1`。
- 每次只能输出两个十进制整数，单行不超过 4096 字节。
- 更详细的说明见 `arena/protocol.py` 的模块文档。

## 时限与判负

- 每手限时 1 秒；每方另有 30 秒总思考时间，只扣除自己回合的用时，用尽即判负。
- 每方首手窗口放宽到 5 秒（含容器启动）。首手超时视为基础设施超时，本局重赛且不计分。
- 非法落子、超时、输出格式错误或超长、进程退出/提前关闭 stdout，均立即判负。

## 对局规则

- 无禁手：任意一方连成五子或更多即获胜；满盘无胜者为和棋。
- Renju：黑棋恰好五连获胜；黑棋长连（六子及以上）、双四、双三为禁手，走出禁手立即判负。白棋五连及以上获胜（含长连）。
- 禁手判定按 RIF 规则递归求解：一个三只有在"再放一子能成活四、且那一子本身不是禁手"时才算三，所以假活三（后续点自身是双三/双四）不计入双三。四不需要递归——补成四的那一手必然成五，而五永远合法。
- 每局由裁判放置一个短开局（2 或 4 子），双方看到相同局面后再落子。一轮系列里每个开局只用一次，开局不足时才重新洗牌。
- 每个赛项打 10 局，双方颜色交替；相邻两局共用同一开局并交换黑白。

## 本地测试

在仓库根目录执行：

```bash
python3 -m arena.local players/example-bot/main.py players/MasoFod/main.py --games 4
python3 -m arena.local players/MasoFod/big.py players/example-bot/main.py --variant big --mode docker
python3 -m unittest discover -s tests
```

`arena.local` 默认用本机解释器运行程序；加上 `--mode docker` 可使用与 CI 相同的沙箱。`--seed` 可以固定开局，便于复现对局。

## 仓库结构

```text
arena/     裁判、棋盘、协议、沙箱、校验与命令行入口
players/   所有参赛程序
operator/  联赛服务端（FastAPI + SQLite，见 operator/README.md）
tests/     单元测试
```

## 友情链接

- [Linux.do](https://linux.do)