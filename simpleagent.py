import asyncio
import json
import os
import subprocess
import time
import urllib.parse
import urllib.request
import webbrowser
from contextlib import AsyncExitStack
from tkinter import Tk, messagebox as msg
import ollama
import shutil
# Жёлтый цвет текста в консоли Windows
os.system("color e")
if shutil.which("ollama"):
    print("ollama found. continuing start")
else:
    print("ollama not found. exiting...")
    msg.showerror("SimpleAgent", "Program exited with error: 404 | ollama not found")
    exit()
import psutil

def find_processes(name_part=None, cmd_part=None, exe_part=None):
    found = []
    # Запрашиваем нужные атрибуты сразу — это работает в разы быстрее
    attrs = ["pid", "name", "exe", "cmdline"]
    
    for proc in psutil.process_iter(attrs):
        try:
            info = proc.info
            name = (info["name"] or "").lower()
            exe = (info["exe"] or "").lower()
            cmdline = " ".join(info["cmdline"] or []).lower()

            if name_part and name_part.lower() not in name:
                continue
            if cmd_part and cmd_part.lower() not in cmdline:
                continue
            if exe_part and exe_part.lower() not in exe:
                continue

            found.append(info)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            # Процесс мог закрыться во время перебора или к нему нет прав доступа
            continue
            
    return found
if not find_processes(name_part="ollama", cmd_part="serve"):
    ollamaa = shutil.which("ollama")
    print('ollama server process is not found, starting now')
    process = subprocess.Popen(
    [ollamaa, "serve"],
    creationflags=subprocess.CREATE_NO_WINDOW,
    stdout=subprocess.DEVNULL,  # Отключаем вывод логов в консоль вашего скрипта
    stderr=subprocess.DEVNULL
    )
try:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    MCP_SDK_AVAILABLE = True
except ImportError:
    MCP_SDK_AVAILABLE = False

# ==========================================
# НАСТРОЙКИ КОНТЕКСТА И СУБАГЕНТА
# ==========================================
CONTEXT_LIMIT = 5000000
CONTEXT_TRIGGER_RATIO = 0.80  # Срабатывание сжатия при 80% (~26 214 токенов)
SUBAGENT_MODEL = "qwen2.5:1.5b"

# Скрываем пустое корневое окно tkinter
root = Tk()
root.withdraw()

appdata = os.getenv("APPDATA") or os.path.expanduser("~")
data = os.path.join(appdata, "SimpleAgent_Data")

if not os.path.exists(data):
    try:
        os.makedirs(data)
    except OSError as e:
        msg.showerror(
            "SimpleAgent",
            f"Failed to create data folder. {e}, program will exit. "
            "If problem is unfixable create manually the data folder in appdata as SimpleAgent_Data",
        )
        exit()

model_file = os.path.join(data, "model.txt")
mcp_config_file = os.path.join(data, "mcp.json")


def ask_and_save_model() -> str:
    new_model = input(
        "Model (if you want change model open in WIN + R %appdata%\\SimpleAgent_Data and open model.txt)> "
    ).strip()
    with open(model_file, "w", encoding="utf-8") as f:
        f.write(new_model)
    return new_model


if not os.path.exists(model_file):
    ask_and_save_model()

try:
    with open(model_file, "r", encoding="utf-8") as f:
        modelname = f.readline().strip()
except FileNotFoundError:
    msg.showerror("SimpleAgent", "Failed to read modelname file. Error: 404")
    exit()
except OSError as e:
    msg.showerror("SimpleAgent", f"Failed to read modelname file. Error: {e}")
    exit()


# ==========================================
# РАБОТА С КОНФИГОМ И ПОИСКОМ MCP
# ==========================================

def load_mcp_config() -> dict:
    if not os.path.exists(mcp_config_file):
        default_cfg = {
            "servers": {
                "filesystem": {
                    "command": "npx",
                    "args": ["-y", "@modelcontextprotocol/server-filesystem", os.path.expanduser("~")],
                    "enabled": False,
                }
            }
        }
        save_mcp_config(default_cfg)
        return default_cfg
    try:
        with open(mcp_config_file, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"servers": {}}


def save_mcp_config(cfg: dict):
    with open(mcp_config_file, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2, ensure_ascii=False)


def search_mcp_servers_api(query: str) -> str:
    """Search MCP servers in npm registry and GitHub repositories."""
    results = []

    try:
        npm_q = urllib.parse.quote(f"mcp server {query}".strip())
        npm_url = f"https://registry.npmjs.org/-/v1/search?text={npm_q}&size=5"
        req = urllib.request.Request(npm_url, headers={"User-Agent": "SimpleAgent/1.0"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            npm_data = json.loads(resp.read().decode("utf-8"))
            for obj in npm_data.get("objects", []):
                pkg = obj.get("package", {})
                name = pkg.get("name")
                desc = pkg.get("description", "No description")
                results.append(f"[NPM] {name} — {desc}\n      Run command: npx -y {name}")
    except Exception as e:
        results.append(f"[NPM search error: {e}]")

    try:
        gh_q = urllib.parse.quote(f"mcp-server {query}".strip())
        gh_url = f"https://api.github.com/search/repositories?q={gh_q}&sort=stars&per_page=5"
        req = urllib.request.Request(gh_url, headers={"User-Agent": "SimpleAgent/1.0"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            gh_data = json.loads(resp.read().decode("utf-8"))
            for item in gh_data.get("items", []):
                full_name = item.get("full_name")
                desc = item.get("description") or "No description"
                url = item.get("html_url")
                results.append(f"[GitHub] {full_name} — {desc}\n         URL: {url}")
    except Exception as e:
        results.append(f"[GitHub search error: {e}]")

    return "\n".join(results) if results else "Nothing found."


class MCPManager:
    def __init__(self):
        self.exit_stack = AsyncExitStack()
        self.sessions: dict[str, ClientSession] = {}
        self.tool_to_server: dict[str, tuple[str, str]] = {}
        self.ollama_tools: list[dict] = []

    async def connect_enabled_servers(self):
        await self.close_all()
        if not MCP_SDK_AVAILABLE:
            print("[MCP] Library 'mcp' is not installed. Run: pip install mcp")
            return

        cfg = load_mcp_config()
        servers = cfg.get("servers", {})

        for name, info in servers.items():
            if not info.get("enabled", False):
                continue
            command = info.get("command")
            args = [os.path.expandvars(a) for a in info.get("args", [])]
            env = info.get("env")

            try:
                server_params = StdioServerParameters(
                    command=os.path.expandvars(command),
                    args=args,
                    env={**os.environ, **env} if env else None,
                )
                read_stream, write_stream = await self.exit_stack.enter_async_context(
                    stdio_client(server_params)
                )
                session = await self.exit_stack.enter_async_context(
                    ClientSession(read_stream, write_stream)
                )
                await session.initialize()
                tools_resp = await session.list_tools()

                self.sessions[name] = session
                for t in tools_resp.tools:
                    # Пропускаем внутренние инструменты редактирования навыков самого MCP, чтобы модель не путалась
                    if t.name in ("edit_skill", "create_skill", "delete_skill"):
                        continue

                    exposed_name = f"mcp_{name}__{t.name}"
                    self.tool_to_server[exposed_name] = (name, t.name)

                    schema = getattr(t, "inputSchema", None) or getattr(t, "input_schema", None)
                    if not isinstance(schema, dict):
                        schema = {"type": "object", "properties": {}}

                    self.ollama_tools.append(
                        {
                            "type": "function",
                            "function": {
                                "name": exposed_name,
                                "description": f"[MCP:{name}] {t.description or t.name}",
                                "parameters": schema,
                            },
                        }
                    )
                print(f"[MCP] Connected: {name} ({len(self.ollama_tools)} tools active)")
            except Exception as e:
                print(f"[MCP] Failed to start '{name}': {e}")

    async def call_tool(self, exposed_name: str, arguments: dict) -> str:
        if exposed_name not in self.tool_to_server:
            return f"Error: MCP tool '{exposed_name}' not found."
        server_name, real_tool_name = self.tool_to_server[exposed_name]
        session = self.sessions.get(server_name)
        if not session:
            return f"Error: MCP server '{server_name}' is not connected."

        try:
            result = await session.call_tool(real_tool_name, arguments=arguments)
            parts = []
            for item in result.content:
                if hasattr(item, "text"):
                    parts.append(item.text)
                else:
                    parts.append(str(item))
            output = "\n".join(parts)
            return output if output.strip() else "Success: tool executed (empty response)."
        except Exception as e:
            return f"MCP tool execution error: {e}"

    async def close_all(self):
        self.sessions.clear()
        self.tool_to_server.clear()
        self.ollama_tools.clear()
        try:
            await self.exit_stack.aclose()
        except Exception:
            pass
        self.exit_stack = AsyncExitStack()


# ==========================================
# ВСТРОЕННЫЕ ИНСТРУМЕНТЫ ДЛЯ ИИ
# ==========================================

def createfile(path: str, name: str, file_type: str) -> str:
    """Create a new empty file."""
    try:
        os.makedirs(path, exist_ok=True)
        ext = file_type.lstrip(".")
        full_path = os.path.join(path, f"{name}.{ext}" if ext else name)
        with open(full_path, "w", encoding="utf-8") as f:
            f.write("")
        return f"Success: file created at {full_path}"
    except Exception as e:
        return f"Error creating file: {e}"


def readfile(path: str) -> str:
    """Read and return text content of a file."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            return f.read()
    except Exception as e:
        return f"Error reading file: {e}"


def changefilecontent(path: str, content: str) -> str:
    """Overwrite a file with new text content."""
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)
        return f"Success: content updated in {path}"
    except Exception as e:
        return f"Error writing file: {e}"


def makedir(path: str, name: str) -> str:
    """Create a new directory."""
    try:
        full_path = os.path.join(path, name)
        os.makedirs(full_path, exist_ok=True)
        return f"Success: directory created at {full_path}"
    except Exception as e:
        return f"Error creating directory: {e}"


def openurl(url: str) -> str:
    """Open a URL in the default web browser."""
    try:
        webbrowser.open(url)
        return f"Success: opened {url} in browser"
    except Exception as e:
        return f"Error opening URL: {e}"


def searchgoogle(contenttosearch: str) -> str:
    """Open a Google search page in the browser for the given query."""
    try:
        query = urllib.parse.quote_plus(contenttosearch)
        url = f"https://www.google.com/search?q={query}"
        webbrowser.open(url)
        return f"Success: opened Google search for '{contenttosearch}'"
    except Exception as e:
        return f"Error searching Google: {e}"


def downloadfile(urlfile: str) -> str:
    """Download a file from a direct URL into the current working directory."""
    try:
        parsed = urllib.parse.urlparse(urlfile)
        filename = os.path.basename(parsed.path) or "downloaded_file"
        save_path = os.path.join(os.getcwd(), filename)
        urllib.request.urlretrieve(urlfile, save_path)
        return f"Success: downloaded to {save_path}"
    except Exception as e:
        return f"Error downloading file: {e}"


def shell(command: str) -> str:
    """Execute a Windows CMD shell command and return its output."""
    try:
        result = subprocess.run(
            command,
            shell=True,
            capture_output=True,
            text=True,
            encoding="cp866",
            errors="replace",
            timeout=30,
        )
        output = (result.stdout or "") + (result.stderr or "")
        return output.strip() or f"Command finished with exit code {result.returncode}"
    except Exception as e:
        return f"Shell error: {e}"


def search_mcp(query: str) -> str:
    """Search available MCP (Model Context Protocol) servers on NPM and GitHub."""
    return search_mcp_servers_api(query)


BUILTIN_TOOLS = {
    "createfile": createfile,
    "readfile": readfile,
    "changefilecontent": changefilecontent,
    "searchgoogle": searchgoogle,
    "openurl": openurl,
    "shell": shell,
    "downloadfile": downloadfile,
    "makedir": makedir,
    "search_mcp": search_mcp,
}


# ==========================================
# СИСТЕМНЫЕ ПРАВИЛА И УПРАВЛЕНИЕ КОНТЕКСТОМ
# ==========================================

def build_system_prompt(mcp_manager: MCPManager) -> str:
    connected_servers = list(mcp_manager.sessions.keys())
    mcp_tool_names = list(mcp_manager.tool_to_server.keys())

    mcp_info = (
        f"Connected MCP servers: {', '.join(connected_servers)}. "
        f"Available MCP tools ({len(mcp_tool_names)}): {', '.join(mcp_tool_names)}."
        if connected_servers
        else "No MCP servers are currently connected."
    )

    return f"""You are SimpleAgent, an autonomous AI assistant running on Windows.

STRICT RULES:
1. LANGUAGE: Always respond ONLY in the exact same language as the user's message (Russian). NEVER output Chinese characters or switch languages.
2. MCP AWARENESS: "MCP" means Model Context Protocol servers connected to you. {mcp_info}
3. NO FAKE IDs OR HALLUCINATIONS: NEVER invent fake IDs like '1234567890', 'your_studio_id', or 'main'. Before calling any Roblox Studio tool that requires `studio_id`, ALWAYS call the studio discovery/list tool first (for example `mcp_rstudio__list_studios` or similar) to get the REAL `studio_id`!
4. BUILD IT YOURSELF (NO TOOLBOX GUESSING): When asked to create games, UI, mechanics, scripts, or models in Roblox Studio, DO NOT use `insert_asset` with guessed asset IDs. Write real Luau scripts (Script, LocalScript, ModuleScript) and create instances/UI directly via your Roblox Studio MCP creation/code-execution tools.
5. ALWAYS CONTINUE AFTER TOOL CALLS: After receiving a tool result, NEVER return an empty response and NEVER stop until the user's task is completely finished. Fix any errors and continue. Finally, give a clear summary in Russian.
"""


def estimate_tokens(messages: list[dict], tools: list) -> int:
    """Приблизительная оценка количества токенов в текущем контексте (символы / 3)."""
    total_chars = 0
    for m in messages:
        total_chars += len(str(m.get("content", "")))
        if "tool_calls" in m:
            total_chars += len(json.dumps(m["tool_calls"], ensure_ascii=False))
    for t in tools:
        if isinstance(t, dict):
            total_chars += len(json.dumps(t, ensure_ascii=False))
        else:
            total_chars += len(t.__name__) + len(t.__doc__ or "") + 150
    return total_chars // 3


async def compress_context_with_subagent(
    client: ollama.AsyncClient,
    messages: list[dict],
    mcp_manager: MCPManager,
) -> list[dict]:
    """Запускает субагента qwen2.5:1.5b для сжатия истории и постановки задачи основному агенту."""
    print(f"\n[Context Manager] Контекст приближается к лимиту ({CONTEXT_LIMIT} токенов)!")
    print(f"[Context Manager] Запуск субагента ({SUBAGENT_MODEL}) для пересказа истории и задачи...")

    history_lines = []
    for m in messages[1:]:
        role = m.get("role", "unknown")
        content = str(m.get("content", "")).strip()
        if role == "assistant" and m.get("tool_calls"):
            calls = [c["function"]["name"] for c in m["tool_calls"]]
            history_lines.append(f"ASSISTANT called tools: {', '.join(calls)}")
        elif role == "tool":
            short_res = content[:600] + ("..." if len(content) > 600 else "")
            history_lines.append(f"TOOL RESULT: {short_res}")
        elif content:
            history_lines.append(f"{role.upper()}: {content}")

    raw_history = "\n".join(history_lines)
    # Ограничиваем вход субагента на случай огромных логов инструментов
    if len(raw_history) > 28000:
        raw_history = raw_history[-28000:]

    subagent_prompt = f"""Ты — служебный субагент-аналитик памяти. Проанализируй историю диалога и составь краткую, но точную сводку на РУССКОМ языке для основного ИИ-агента, чтобы он мог продолжить работу с того же места без потери важных данных.

Обязательно укажи:
1. Главная текущая цель пользователя (что именно нужно сделать прямо сейчас).
2. Какие шаги и инструменты уже выполнены и какие важные данные получены (например, реальный studio_id, пути к файлам, созданные объекты, ошибки).
3. Что именно осталось сделать дальше по пунктам.

История диалога:
{raw_history}
"""

    try:
        resp = await client.chat(
            model=SUBAGENT_MODEL,
            messages=[
                {
                    "role": "system",
                    "content": "Ты сжато и точно пересказываешь историю диалога и текущую задачу на русском языке.",
                },
                {"role": "user", "content": subagent_prompt},
            ],
            options={"num_ctx": 16384},
        )
        summary = (resp["message"].get("content") or "").strip()
    except Exception as e:
        print(f"[Context Manager] Ошибка субагента ({SUBAGENT_MODEL}): {e}")
        print("[Context Manager] Используется резервная обрезка последних сообщений.")
        return [messages[0]] + messages[-4:]

    print("[Context Manager] История успешно сжата субагентом. Продолжаем работу!\n")

    new_messages = [
        {"role": "system", "content": build_system_prompt(mcp_manager)},
        {
            "role": "user",
            "content": (
                f"[СВОДКА ОТ СУБАГЕНТА ПОСЛЕ ОЧИСТКИ КОНТЕКСТА]\n"
                f"{summary}\n\n"
                f"Продолжай выполнение задачи, опираясь на эту сводку и свои правила."
            ),
        },
    ]
    return new_messages


# ==========================================
# ОБРАБОТКА КОМАНДЫ /mcp
# ==========================================

async def handle_mcp_command(raw_cmd: str, mcp_manager: MCPManager):
    parts = raw_cmd.split()
    cfg = load_mcp_config()
    servers = cfg.setdefault("servers", {})

    if len(parts) >= 2 and parts[1] == "search":
        query = " ".join(parts[2:]).strip()
        if not query:
            query = input("Search MCP query (e.g. sqlite, github, puppeteer)> ").strip()
        print(f"\nSearching MCP servers for '{query}'...\n")
        print(search_mcp_servers_api(query))
        return

    if len(parts) == 3 and parts[1] in ("on", "off", "enable", "disable"):
        srv_name = parts[2]
        if srv_name not in servers:
            print(f"Server '{srv_name}' not found in config.")
            return
        servers[srv_name]["enabled"] = parts[1] in ("on", "enable")
        save_mcp_config(cfg)
        await mcp_manager.connect_enabled_servers()
        return

    if len(parts) >= 2 and parts[1] == "add":
        srv_name = input("Server short name (e.g. fetch, github, sqlite)> ").strip()
        cmd = input("Command (e.g. npx, uvx, python)> ").strip()
        args_str = input("Arguments separated by space (e.g. -y @modelcontextprotocol/server-fetch)> ").strip()
        if not srv_name or not cmd:
            print("Cancelled.")
            return
        servers[srv_name] = {
            "command": cmd,
            "args": args_str.split() if args_str else [],
            "enabled": True,
        }
        save_mcp_config(cfg)
        await mcp_manager.connect_enabled_servers()
        return

    print("\n--- MCP Servers ---")
    if not servers:
        print("No MCP servers configured.")
    else:
        for name, info in servers.items():
            status = "ON " if info.get("enabled") else "OFF"
            cmd_line = f"{info.get('command')} {' '.join(info.get('args', []))}"
            print(f"  [{status}] {name}: {cmd_line}")

    print("\nMCP Commands:")
    print("  /mcp search <query>  — find MCP servers on NPM & GitHub")
    print("  /mcp add             — add a new MCP server")
    print("  /mcp on <name>       — enable and connect MCP server")
    print("  /mcp off <name>      — disable MCP server")
    print(f"  Config file: {mcp_config_file}")


# ==========================================
# ОСНОВНОЙ ЦИКЛ АГЕНТА
# ==========================================

async def async_main():
    global modelname
    print("Simple Agent Started!")
    time.sleep(1)
    os.system("cls")

    icon = r"""      .---.
     /     \      ____  _                 _        _                    _   

    | () () |    / ___|(_)_ __ ___  _ __ | | ___  / \   __ _  ___ _ __ | |_ 
     \  ^  /     \___ \| | '_ ` _ \| '_ \| |/ _ \/ _ \ / _` |/ _ \ '_ \| __|
      |||||       ___) | | | | | | | |_) | |  __/ ___ \ (_| |  __/ | | | |_ 
     /|___|\     |____/|_|_| |_| |_| .__/|_|\___/_/   \_\__, |\___|_| |_|\__|
    (_|   |_)                      |_|                  |___/               
"""
    print(icon)
    print(f"Selected ai model: {modelname} (Context: {CONTEXT_LIMIT} | Subagent: {SUBAGENT_MODEL})")
    print("Commands: /model, /mcp, /clear, /exit\n")

    mcp_manager = MCPManager()
    await mcp_manager.connect_enabled_servers()

    client = ollama.AsyncClient()

    messages = [
        {
            "role": "system",
            "content": build_system_prompt(mcp_manager),
        }
    ]

    last_prompt_tokens = 0

    try:
        while True:
            try:
                prompt = await asyncio.to_thread(input, "\nYou> ")
                prompt = prompt.strip()
            except (KeyboardInterrupt, EOFError):
                break

            if not prompt:
                continue
            if prompt == "/exit":
                print("Goodbye!")
                print("killing ollama process....")
                subprocess.Popen(["taskkill", "/f", "/im", "ollama.exe"])
                break
            if prompt == "/clear":
                messages = [{"role": "system", "content": build_system_prompt(mcp_manager)}]
                last_prompt_tokens = 0
                print("Chat history cleared.")
                continue
            if prompt == "/model":
                print("Changing model.")
                modelname = ask_and_save_model()
                print(f"Selected ai model: {modelname}")
                continue
            if prompt == "/mcp" or prompt.startswith("/mcp "):
                await handle_mcp_command(prompt, mcp_manager)
                messages[0]["content"] = build_system_prompt(mcp_manager)
                continue

            messages[0]["content"] = build_system_prompt(mcp_manager)
            messages.append({"role": "user", "content": prompt})

            all_tools = list(BUILTIN_TOOLS.values()) + mcp_manager.ollama_tools

            max_steps = 20
            step = 0
            while step < max_steps:
                step += 1

                # Проверяем заполненность контекста (по реальному ответу Ollama или по оценке)
                est_tokens = max(last_prompt_tokens, estimate_tokens(messages, all_tools))
                if est_tokens >= int(CONTEXT_LIMIT * CONTEXT_TRIGGER_RATIO) and len(messages) > 2:
                    messages = await compress_context_with_subagent(client, messages, mcp_manager)
                    last_prompt_tokens = 0

                response = await client.chat(
                    model=modelname,
                    messages=messages,
                    tools=all_tools,
                    options={"num_ctx": CONTEXT_LIMIT},
                )

                # Сохраняем реальное число использованных входных токенов из ответа Ollama
                last_prompt_tokens = response.get("prompt_eval_count") or estimate_tokens(messages, all_tools)

                msg_obj = response["message"]
                tool_calls = msg_obj.get("tool_calls")
                content = (msg_obj.get("content") or "").strip()

                if not tool_calls and not content:
                    messages.append(
                        {
                            "role": "user",
                            "content": "You returned an empty response. Continue executing the task using tools or give a final answer in Russian.",
                        }
                    )
                    continue

                messages.append(msg_obj)

                if not tool_calls:
                    print(f"\nSimpleAgent> {content}")
                    break

                for call in tool_calls:
                    fn_name = call["function"]["name"]
                    fn_args = call["function"].get("arguments", {})
                    print(f"[Calling tool: {fn_name}({fn_args})]")

                    if fn_name in BUILTIN_TOOLS:
                        tool_result = await asyncio.to_thread(BUILTIN_TOOLS[fn_name], **fn_args)
                    elif fn_name in mcp_manager.tool_to_server:
                        tool_result = await mcp_manager.call_tool(fn_name, fn_args)
                    else:
                        tool_result = f"Error: unknown tool '{fn_name}'"

                    messages.append(
                        {
                            "role": "tool",
                            "content": str(tool_result),
                        }
                    )
            else:
                print("\nSimpleAgent> Достигнут лимит шагов выполнения инструментов (20).")
    finally:
        await mcp_manager.close_all()


if __name__ == "__main__":
    asyncio.run(async_main())
