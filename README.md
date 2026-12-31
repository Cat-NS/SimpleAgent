# SimpleAgent
This is an local ai agent app. Agent may: search in internet (or open url), execute shell commands, change file (or create file or other), makedir.
# How to install:
1. Go to releases and download last release file (SimpleAgentInstaller.exe)
2. Open it with admin perms (to add program in path)
3. When app say Install completed close the notification
4. open cmd
5. enter there simpleagent
6. enter there any ai model (from your ollama)
7. done!

# Known issues
1. 404 | Ollama not found - Download ollama from the official site (find there powershell command and paste it to powershell)
2. Application crashing on start - maybe the ai model not found, use ollama pull (model name)
3. Agent dont wants use tools to change file and other - Try disable connected mcp and try again
4. Cant open file - Install python.
