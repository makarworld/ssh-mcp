---
name: ssh-mcp
description: Always use local MCP ssh-mcp for SSH/VPS operations (commands, disk/load/process checks, logs, file upload/download) instead of paramiko scripts or raw ssh/plink. Trigger: any VPS/remote server task, server names from list_servers, deploy/restart/debug on SSH hosts.
---

# ssh-mcp (always-on)

Локальный MCP-прокси SSH: пул соединений на сервер, секреты в `%APPDATA%\ssh-mcp\config.toml` — агенту они не видны. Никогда не пиши одноразовые `paramiko` / `ssh` / `plink` / `sshpass` скрипты для VPS, не проси и не свети логины/пароли/ключи — всё через тулы `ssh-mcp`.

## Тулы

| Tool | Args | Result |
|------|------|--------|
| `list_servers` | — | `{ok, servers:[{name, description, connected}]}` — имена для `server` |
| `run_command` | `server`, `command`, `timeout_s?` | `{ok, exit_code, stdout, stderr, truncated, duration_ms}` |
| `upload_file` | `server`, `local_path`, `remote_path` | `{ok, bytes, ...}` (SFTP) |
| `download_file` | `server`, `remote_path`, `local_path` | `{ok, bytes, ...}` (SFTP) |
| `close_connection` | `server?` | сбросить пул (одного сервера или всех) |

## Как использовать

1. Не знаешь точное имя сервера → сначала `list_servers` (там name + description + `connected`).
2. Одна операция = один `run_command`. Для цепочки используй `&&` / `;` внутри одной строки.
3. **Нет TTY и cwd не сохраняется между вызовами**: всегда `cd /path && cmd`; не запускай интерактив (`vim`, `top`, `less`, `ssh` внутри ssh). Используй `top -bn1`, `docker ps`, `systemctl --no-pager status`, `journalctl --no-pager -n 100`.
4. `ok=false` бывает при ненулевом `exit_code` (смотри `stderr`) и при ошибке/таймауте (`error`). Таймаут задавай `timeout_s` для долгих команд; не ретрай команду вслепую (соединение переиспользуется, переподключение — на следующем вызове).
5. Вывод режется до `max_output_chars` (`truncated:true`) — проси `head`/`tail`/`grep`/`--oneline | head -20`, не тяни мегабайты в контекст.
6. Загрузка/скачивание файлов — только `upload_file` / `download_file` (не scp/paramiko), локальные пути — на этой машине.
7. Сервер недоступен по direct — профиль сам пробует прокси и обратно (кэш маршрута). Ошибка `failed to connect` — сообщи пользователю, не меняй конфиг сам.
8. Новый сервер: пользователь сам добавляет профиль в `%APPDATA%\ssh-mcp\config.toml` (шаблон — `config.example.toml` в репо `D:\Users\User\Projects\ssh-mcp`). Запущенный процесс конфиг не перечитывает — новый сервер виден в новой сессии. Не читай секреты из конфига в чат и не выводи их.
9. Если MCP-тулы `ssh-mcp` недоступны в сессии — сначала проверь `~/.config/opencode/opencode.json` (`mcp.ssh-mcp`) / `~/.cursor/mcp.json`; не заменяй paramiko-скриптом без явного разрешения.

## Частые диагностики

```
df -h; echo ---; df -ih
uptime; echo ---; nproc; echo ---; free -h
ps -eo pid,pcpu,pmem,rss,etime,comm --sort=-pcpu | head -15
docker ps -a --format 'table {{.Names}}\t{{.Status}}\t{{.Ports}}'
systemctl --no-pager --failed
du -xh --max-depth=2 / | sort -h | tail -15
```

## Примеры

- «Проверь vpn.abuztrade.ru» → `run_command(server="vpn", command="df -h /; uptime; free -h")`.
- «Перезапусти сервис на grindai» → `run_command(server="grindai", command="docker restart <name>", timeout_s=120)`.
- «Залить конфиг на freetts» → `upload_file(server="freetts", local_path="...", remote_path="...")`.
