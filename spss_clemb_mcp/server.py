#!/usr/bin/env python3
"""
SPSS Modeler clemb.exe を実行する MCP サーバー (mcp v2 / FastMCP)
"""
import asyncio
import subprocess
import functools
import json
import os
import tempfile
from typing import Any

from mcp.server.mcpserver import MCPServer as FastMCP
from .config import get_config

mcp = FastMCP("spss-modeler-clemb")


def _mask_cmd(cmd: list[str]) -> list[str]:
    """コマンドライン引数リストからパスワードをマスクするヘルパー関数"""
    masked = []
    skip_mask = False
    for c in cmd:
        if skip_mask:
            masked.append("********")
            skip_mask = False
        else:
            masked.append(c)
            if c == "-password":
                skip_mask = True
    return masked


def _get_server_config(arguments: dict, config) -> dict:
    """サーバー設定を取得するヘルパー関数"""
    return config.get_server_config(
        hostname=arguments.get("hostname"),
        port=arguments.get("port"),
        username=arguments.get("username"),
        password=arguments.get("password"),
        server_directory=arguments.get("server_directory")
    )


@mcp.tool(
    description=(
        "SPSS Modeler の clemb.exe を実行します。"
        "ストリームファイル、スクリプト、またはその両方を実行できます"
    )
)
async def execute_clemb(
    stream_file: str | None = None,
    script: str | None = None,
    script_file: str | None = None,
    hostname: str | None = None,
    port: int | None = None,
    username: str | None = None,
    password: str | None = None,
    server_directory: str | None = None,
    parameters: dict[str, str] | None = None,
    working_directory: str | None = None,
    log_file: str | None = None,
) -> str:
    """clemb.exe を実行（ストリーム、スクリプト、またはその両方）"""
    config = get_config()
    if parameters is None:
        parameters = {}

    # working_directory の解決
    if not working_directory and stream_file and not hostname:
        if os.path.isabs(stream_file):
            working_directory = os.path.dirname(stream_file)
        else:
            working_directory = os.path.dirname(os.path.abspath(stream_file))

    if not working_directory:
        working_directory = config.default_working_directory

    # パラメータ検証
    if not (stream_file or script or script_file):
        return "Error: At least one of 'stream_file', 'script', or 'script_file' must be provided"

    if script and script_file:
        return "Error: 'script' and 'script_file' cannot be specified at the same time"

    # parameters は clemb.exe のコマンドライン (-P key=value) にも渡るため、
    # 名前は識別子に限定し、値は改行・二重引用符を拒否する
    # (Windows のコマンドライン引数の区切りが崩れるのを防ぐ)
    for key, value in parameters.items():
        if not str(key).isidentifier():
            return f"Error: Invalid parameter name '{key}'. Must be a valid identifier."
        if any(ch in str(value) for ch in ('\r', '\n', '\x00', '"')):
            return f"Error: Invalid value for parameter '{key}'. Newlines, NUL and double quotes are not allowed."

    # サーバー設定を取得
    arguments = dict(
        hostname=hostname, port=port, username=username,
        password=password, server_directory=server_directory
    )
    server_config = _get_server_config(arguments, config)
    hostname = server_config["hostname"]
    port = server_config["port"]
    username = server_config["username"]
    password = server_config["password"]
    server_directory = server_config["server_directory"]

    # 一時ファイル管理
    use_temp_file = False
    actual_script_file = None

    if script:
        # インラインスクリプトの場合は一時ファイルを作成
        try:
            temp_dir = working_directory if (working_directory and os.path.exists(working_directory)) else None

            script_with_params = ""
            for key, value in parameters.items():
                escaped_val = json.dumps(str(value), ensure_ascii=False)
                script_with_params += f"{key} = u{escaped_val}\n"
            if script_with_params:
                script_with_params += "\n"
            script_with_params += script

            temp_file = tempfile.NamedTemporaryFile(
                mode='w', suffix='.py', delete=False,
                encoding='utf-8', dir=temp_dir
            )
            temp_file.write(script_with_params)
            temp_file.flush()
            actual_script_file = temp_file.name
            temp_file.close()
            use_temp_file = True
        except Exception as e:
            return f"Error creating temporary script file: {str(e)}"
    elif script_file:
        check_path = script_file if os.path.isabs(script_file) else os.path.join(working_directory or os.getcwd(), script_file)
        if not os.path.exists(check_path):
            return f"Error: Script file not found: {script_file} (checked: {check_path})"
        actual_script_file = script_file

    # ストリームファイルのパス解決（ローカルモード）
    if stream_file and not hostname:
        if not os.path.isabs(stream_file):
            stream_file = os.path.abspath(
                os.path.join(working_directory, stream_file) if working_directory else stream_file
            )

    try:
        cmd = [config.clemb_path]

        if hostname:
            cmd.extend(["-server", "-hostname", hostname])
            if port:
                cmd.extend(["-port", str(port)])
            if username:
                cmd.extend(["-username", username])
            if password:
                cmd.extend(["-password", password])
            if server_directory:
                cmd.extend(["-server_directory", server_directory])

        if stream_file:
            cmd.extend(["-stream", stream_file])

        if actual_script_file:
            cmd.extend(["-script", actual_script_file])
        elif not stream_file:
            return "Error: 'stream_file' is required when script is not provided"

        for key, value in parameters.items():
            cmd.extend(["-P", f"{key}={value}"])

        cmd.append("-execute")

        if log_file:
            cmd.extend(["-log", log_file])

        env = os.environ.copy()
        env['JAVA_TOOL_OPTIONS'] = '-Dfile.encoding=UTF-8 -Dclient.encoding.override=UTF-8 -Dsun.jnu.encoding=UTF-8'
        env['PYTHONIOENCODING'] = 'utf-8'

        loop = asyncio.get_running_loop()
        result = await loop.run_in_executor(
            None,
            functools.partial(
                subprocess.run,
                cmd,
                cwd=working_directory,
                capture_output=True,
                text=True,
                encoding='utf-8',
                errors='replace',
                timeout=config.default_timeout,
                env=env,
            )
        )

        masked_cmd = _mask_cmd(cmd)
        cmd_str = " ".join(f'"{c}"' if " " in c else c for c in masked_cmd)
        output = f"Exit Code: {result.returncode}\n\n"
        output += f"=== COMMAND ===\n{cmd_str}\n\n"
        output += "=== STDOUT ===\n"
        output += (result.stdout if result.stdout else "(empty)") + "\n"
        output += "\n=== STDERR ===\n"
        output += (result.stderr if result.stderr else "(empty)") + "\n"

        if log_file:
            log_path = log_file if os.path.isabs(log_file) else os.path.join(working_directory or os.getcwd(), log_file)
            if os.path.exists(log_path):
                try:
                    with open(log_path, 'r', encoding='utf-8', errors='replace') as f:
                        log_content = f.read()
                    output += f"\n=== LOG FILE ({log_file}) ===\n"
                    output += log_content if log_content else "(empty)\n"
                except Exception as e:
                    output += f"\n=== LOG FILE ({log_file}) ===\n"
                    output += f"Error reading log file: {str(e)}\n"
            else:
                output += f"\n=== LOG FILE ({log_file}) ===\n"
                output += "Log file not found\n"

        return output

    except subprocess.TimeoutExpired:
        return f"Error: clemb.exe execution timed out after {config.default_timeout} seconds"
    except FileNotFoundError:
        return f"Error: clemb.exe not found at {config.clemb_path}"
    except Exception as e:
        return f"Error executing clemb.exe: {str(e)}"
    finally:
        if use_temp_file and actual_script_file:
            try:
                if os.path.exists(actual_script_file):
                    os.unlink(actual_script_file)
            except OSError:
                pass


def main():
    """サーバーを起動"""
    mcp.run()


if __name__ == "__main__":
    main()

# Made with Bob
