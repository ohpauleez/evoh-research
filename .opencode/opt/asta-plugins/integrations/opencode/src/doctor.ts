import { execFile } from "node:child_process"
import { promisify } from "node:util"

const execute = promisify(execFile)

async function commandVersion(command: string): Promise<string | undefined> {
  try {
    const result = await execute(command, ["--version"], { timeout: 15_000 })
    return (result.stdout || result.stderr).trim()
  } catch {
    return undefined
  }
}

export async function doctor(version: string): Promise<string> {
  const [python, uv, asta] = await Promise.all([commandVersion("python3"), commandVersion("uv"), commandVersion("asta")])
  const pythonVersion = /Python (\d+)\.(\d+)/.exec(python ?? "")
  const pythonOK = pythonVersion && (+pythonVersion[1] > 3 || (+pythonVersion[1] === 3 && +pythonVersion[2] >= 11))
  const astaVersion = /\b\d+\.\d+\.\d+\b/.exec(asta ?? "")?.[0]
  return [
    `Asta skills version: ${version}`,
    `Python 3.11+: ${pythonOK ? python : "missing or too old"}`,
    `uv: ${uv ?? "missing"}`,
    `asta: ${asta ?? "missing"}${asta && astaVersion !== version ? ` (expected ${version})` : ""}`,
    "",
    ...(astaVersion === version ? ["CLI and skills versions match."] : [
      "Install/update with /asta-skills setup in OpenCode, or:",
      `uv tool install --force "git+https://github.com/allenai/asta-plugins.git@v${version}"`,
      "For this fork or an unreleased checkout, install from its local path instead:",
      'uv tool install --force "/absolute/path/to/asta-plugins"',
    ]),
    "Authenticate separately with `asta auth login` when needed.",
  ].join("\n")
}
