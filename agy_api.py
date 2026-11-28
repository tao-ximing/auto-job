# 副本：来自 agy-plugin-cc 仓库 plugins/agy/skills/agy-api/agy_api.py（版本见 __version__）。
# 不要只在这里改：改源仓库，再整个文件覆盖过来，并更新源仓库 ARCHITECTURE.md「复制到了哪些项目」那张表。
"""把 agy CLI（Antigravity，用 Gemini 订阅额度）当成一个干净的 LLM API 来调用。

agy 默认 agent 带着一大段写代码用的系统提示词和几十个工具（一次调用 1 万多 token 的固定开销，
回答也会往"工程助手"的方向偏）。这里每次调用都用一个精简 agent：
  excludeDefaultComponents: true + tools: []，agent.md 的正文 = 你给的 system 指令。
实测（2026-11-28，agy 1.5.18）：固定开销约 420 输入 token，system 指令确实生效。

用法（Python）：
    import sys, os; sys.path.insert(0, os.path.expanduser("~/.claude/skills/agy-api"))
    import agy_api
    r = agy_api.generate("给我 10 个……的点子", system="你是一个……", model="gemini-4-neon-high")
    print(r.text, r.usage)
    data = agy_api.generate_json("……", schema={...})          # 返回解析好的 dict
    chat = agy_api.Chat(system="……"); chat.send("……"); chat.send("接着说")

用法（命令行）：
    agy_api.py "prompt"                       # 也可以用 - 或不给 prompt，从 stdin 读
    agy_api.py -s "system 指令" -m gemini-4-neon-high "prompt"
    agy_api.py -S system.md --json --schema schema.json < input.txt
    agy_api.py --continue <conversation_id> "接着上次说"
    agy_api.py --meta ...                     # stderr 打印 conversation_id、用量、耗时
"""
__version__ = "0.1.0"

import argparse, hashlib, json, os, shutil, subprocess, sys, tempfile
from dataclasses import dataclass, field

DEFAULT_MODEL = os.environ.get("AGY_API_MODEL", "gemini-4-neon-medium")
HOME = os.path.expanduser(os.environ.get("AGY_API_HOME", "~/.cache/agy-api"))
AGY = os.environ.get("AGY_BIN") or shutil.which("agy") or os.path.expanduser("~/.local/bin/agy")
AGENT = "raw"
DEFAULT_TIMEOUT = 300   # 秒


class AgyError(Exception):
    """agy 不在、超时、返回 ERROR 或输出解析不了。"""


@dataclass
class Result:
    text: str
    conversation_id: str
    usage: dict = field(default_factory=dict)   # input_tokens / output_tokens / thinking_tokens / total_tokens
    duration: float = 0.0
    num_turns: int = 0
    model: str = ""
    workspace: str = ""   # 这次用的工作目录（里面是自动生成的 agent.md），排查问题用


def _workspace(system):
    """每种 system 指令一个工作目录（按内容哈希），里面放精简 agent。
    agy 只在 cwd 的 .agents/agents/ 里找自定义 agent；独立目录也保证不会读到调用方项目里的 AGENTS.md 等文件。"""
    d = os.path.join(HOME, hashlib.sha256(system.encode()).hexdigest()[:16])
    f = os.path.join(d, ".agents", "agents", AGENT, "agent.md")
    if not os.path.exists(f):
        os.makedirs(os.path.dirname(f), mode=0o700, exist_ok=True)
        body = ("---\nname: raw\ndescription: Plain LLM call via agy_api.py. No tools, no default prompt sections.\n"
                "mainAgent: true\nexcludeDefaultComponents: true\ninheritCustomizations: false\ninheritMcp: false\n"
                "tools: []\n---\n\n" + system.strip() + "\n")
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(f), suffix=".tmp")   # 线程 / 进程各自一个临时文件
        with os.fdopen(fd, "w") as fh:
            fh.write(body)
        os.replace(tmp, f)   # 并发调用时不会读到写了一半的文件
    return d


def generate(prompt, system="", model=None, conversation_id=None, timeout=DEFAULT_TIMEOUT, project=None):
    """一次调用。不传 conversation_id 就是一个全新的对话（和其他调用的上下文互不相通）。
    prompt 走 stdin（stream-json），长度不受命令行参数限制（实测 160KB 正常）。
    conversation_id：接着某次对话继续（system 必须和那次相同，否则找不到同一个 agent）。
    project：透传 agy 的 --project，只用来在 agy 的历史里归类，不影响隔离。"""
    if not os.path.exists(AGY):
        raise AgyError(f"找不到 agy（{AGY}）")
    model = model or DEFAULT_MODEL
    cmd = [AGY, "-p=", "--input-format", "stream-json", "--output-format", "stream-json",
           "--agent", AGENT, "--model", model, "--disable-slash-commands", "--print-timeout", f"{timeout}s"]
    if conversation_id:
        cmd += ["--conversation", conversation_id]
    if project:
        cmd += ["--project", project]
    ws = _workspace(system)
    stdin = json.dumps({"event": "user", "message": {"role": "user", "content": prompt}}) + "\n"
    try:
        p = subprocess.run(cmd, input=stdin, capture_output=True, text=True,
                           cwd=ws, timeout=timeout + 30)
    except subprocess.TimeoutExpired:
        raise AgyError(f"超时（{timeout}s）")
    res = None
    for line in p.stdout.splitlines():
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if ev.get("event") == "result":
            res = ev["result"]
    if res is None:
        raise AgyError(f"没有拿到结果（退出码 {p.returncode}）：{(p.stderr or p.stdout)[-500:]}")
    if res.get("status") != "SUCCESS":
        raise AgyError(f"agy {res.get('status')}: {res.get('error') or res.get('response')}"[:500])
    return Result(text=res.get("response", ""), conversation_id=res.get("conversation_id", ""),
                  usage=res.get("usage", {}), duration=res.get("duration_seconds", 0.0),
                  num_turns=res.get("num_turns", 0), model=model, workspace=ws)


def parse_json(text):
    """从回答里取出 JSON（容忍 ```json 代码块和前后的多余文字）。"""
    t = text.strip()
    if t.startswith("```"):
        t = t.split("\n", 1)[1].rsplit("```", 1)[0]
    starts = [i for i in (t.find("{"), t.find("[")) if i >= 0]
    if not starts:
        raise ValueError("回答里没有 JSON")
    i = min(starts)
    j = t.rindex("}" if t[i] == "{" else "]")
    return json.loads(t[i:j + 1])


def _json_instruction(schema):
    s = "Reply with only one JSON value (no code fence, no other text)"
    return s + (f" matching this JSON Schema:\n{json.dumps(schema, ensure_ascii=False)}" if schema else ".")


def generate_json(prompt, schema=None, system="", model=None, timeout=DEFAULT_TIMEOUT, retries=1, meta=False,
                  project=None):
    """要求只回 JSON 并解析。不用 agy 的 --json-schema：精简 agent 没有结构化输出组件，会反复重试。
    解析失败时在同一个对话里让它重答（最多 retries 次）。只检查 schema 顶层的 required 键。
    meta=True 时返回 (data, Result)。"""
    r = generate(f"{prompt}\n\n---\n\n{_json_instruction(schema)}", system, model, timeout=timeout, project=project)
    for attempt in range(retries + 1):
        try:
            data = parse_json(r.text)
            missing = [k for k in (schema or {}).get("required", []) if not isinstance(data, dict) or k not in data]
            if missing:
                raise ValueError(f"缺少字段 {missing}")
            return (data, r) if meta else data
        except ValueError as e:
            if attempt == retries:
                raise AgyError(f"JSON 解析失败（{e}）：{r.text[:300]}")
            r = generate(f"That reply was not usable ({e}). {_json_instruction(schema)}",
                         system, model, r.conversation_id, timeout, project)


class Chat:
    """多轮对话：同一个 system，自动带上 conversation_id。"""

    def __init__(self, system="", model=None, timeout=DEFAULT_TIMEOUT, conversation_id=None, project=None):
        self.system, self.model, self.timeout, self.conversation_id = system, model, timeout, conversation_id
        self.project = project
        self.last = None

    def send(self, prompt):
        self.last = generate(prompt, self.system, self.model, self.conversation_id, self.timeout, self.project)
        self.conversation_id = self.last.conversation_id
        return self.last.text


def main():
    ap = argparse.ArgumentParser(description="Call agy as a plain LLM API (no agy system prompt, no tools).")
    ap.add_argument("prompt", nargs="?", help="prompt；不给或给 - 时从 stdin 读")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("-s", "--system", default="", help="system 指令")
    g.add_argument("-S", "--system-file", help="从文件读 system 指令")
    ap.add_argument("-m", "--model", default=None, help=f"模型（默认 {DEFAULT_MODEL}；agy models 列出全部）")
    ap.add_argument("--continue", dest="conversation", help="接着这个 conversation_id 继续（system 要和那次一样）")
    ap.add_argument("--json", action="store_true", help="要求只回 JSON，解析后输出")
    ap.add_argument("--schema", help="JSON Schema 文件（隐含 --json）")
    ap.add_argument("--project", help="agy 的 --project（只用来在 agy 历史里归类）")
    ap.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT)
    ap.add_argument("--meta", action="store_true", help="stderr 打印 conversation_id / 用量 / 耗时")
    a = ap.parse_args()
    prompt = sys.stdin.read() if a.prompt in (None, "-") else a.prompt
    system = open(a.system_file).read() if a.system_file else a.system
    try:
        if a.json or a.schema:
            if a.conversation:
                ap.error("--json 不支持 --continue；需要的话在 prompt 里自己写格式要求")
            schema = json.load(open(a.schema)) if a.schema else None
            data, r = generate_json(prompt, schema, system, a.model, a.timeout, meta=True,
                                    project=a.project)
            print(json.dumps(data, ensure_ascii=False, indent=2))
        else:
            r = generate(prompt, system, a.model, a.conversation, a.timeout, a.project)
            print(r.text)
    except AgyError as e:
        print(f"agy_api: {e}", file=sys.stderr)
        sys.exit(1)
    if a.meta:
        print(json.dumps({"conversation_id": r.conversation_id, "model": r.model, "usage": r.usage,
                          "duration": r.duration, "num_turns": r.num_turns, "workspace": r.workspace}), file=sys.stderr)


if __name__ == "__main__":
    main()
