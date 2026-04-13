from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path


@dataclass
class VerificationResult:
    property_name: str
    passed: bool
    detail: str


def build_command_env() -> dict[str, str]:
    env = os.environ.copy()
    current_path = env.get("PATH", "")

    if shutil.which("mcrl22lps", path=current_path):
        return env

    fallback_bin = Path("/Applications/mCRL2.app/Contents/bin")
    if fallback_bin.exists():
        if str(fallback_bin) not in current_path.split(":"):
            env["PATH"] = f"{current_path}:{fallback_bin}" if current_path else str(fallback_bin)
    return env


def run_command(command: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command,
        cwd=cwd,
        text=True,
        capture_output=True,
        env=build_command_env(),
        check=False,
    )


def require_tool(tool: str) -> None:
    if shutil.which(tool, path=build_command_env().get("PATH")) is None:
        raise FileNotFoundError(f"Required tool '{tool}' was not found in PATH.")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Build and verify an mCRL2 message model."
    )
    parser.add_argument(
        "message",
        help="Message model id or path. Examples: 1, msgs/1, src/msgs/1.mcrl2",
    )
    parser.add_argument(
        "--property",
        dest="properties",
        action="append",
        help="Specific property file name or path. Can be passed multiple times.",
    )
    parser.add_argument(
        "--keep-artifacts",
        action="store_true",
        help="Keep generated .lps and .pbes files in the build directory.",
    )
    return parser.parse_args()


def resolve_repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def resolve_message_path(repo_root: Path, raw_message: str) -> Path:
    candidate = Path(raw_message)
    candidates = []

    if candidate.suffix == ".mcrl2":
        candidates.extend(
            [
                repo_root / candidate,
                repo_root / "src" / candidate,
            ]
        )
    else:
        candidates.extend(
            [
                repo_root / "src" / "msgs" / f"{raw_message}.mcrl2",
                repo_root / "src" / f"{raw_message}.mcrl2",
            ]
        )
        if "/" in raw_message or "\\" in raw_message:
            normalized = Path(raw_message)
            candidates.extend(
                [
                    repo_root / normalized.with_suffix(".mcrl2"),
                    repo_root / "src" / normalized.with_suffix(".mcrl2"),
                ]
            )

    for path in candidates:
        if path.exists():
            return path.resolve()

    searched = "\n".join(f"  - {path}" for path in candidates)
    raise FileNotFoundError(f"Could not find message model. Searched:\n{searched}")


def resolve_property_paths(
    repo_root: Path,
    property_args: list[str] | None,
    message_path: Path,
) -> list[Path]:
    message_key = message_path.stem
    message_dir = repo_root / "properties" / message_key

    if not property_args:
        preferred = sorted(message_dir.glob("*.mcf"))
        if preferred:
            return preferred

        preferred = sorted((repo_root / "properties").glob("*.mcf"))
        if preferred:
            return preferred
        return sorted((repo_root / "properties").glob("*/*.mcf"))

    resolved: list[Path] = []
    for raw_property in property_args:
        candidate = Path(raw_property)
        candidates = [
            repo_root / candidate,
            repo_root / "properties" / candidate,
            message_dir / candidate,
        ]
        if candidate.suffix != ".mcf":
            candidates.extend(
                [
                    repo_root / f"{raw_property}.mcf",
                    repo_root / "properties" / f"{raw_property}.mcf",
                    message_dir / f"{raw_property}.mcf",
                ]
            )

        for path in candidates:
            if path.exists():
                resolved.append(path.resolve())
                break
        else:
            searched = "\n".join(f"  - {path}" for path in candidates)
            raise FileNotFoundError(f"Could not find property file. Searched:\n{searched}")

    return resolved


def build_model(repo_root: Path, message_path: Path) -> Path:
    sorts_path = repo_root / "src" / "sorts.mcrl2"
    if not sorts_path.exists():
        raise FileNotFoundError(f"Shared sorts file not found: {sorts_path}")

    build_dir = repo_root / "build"
    build_dir.mkdir(exist_ok=True)

    model_name = f"msg_{message_path.stem}"
    output_path = build_dir / f"{model_name}.mcrl2"
    content = sorts_path.read_text(encoding="utf-8").rstrip() + "\n\n" + message_path.read_text(
        encoding="utf-8"
    ).lstrip()
    output_path.write_text(content, encoding="utf-8")
    return output_path


def verify_property(
    repo_root: Path,
    model_path: Path,
    property_path: Path,
    keep_artifacts: bool,
) -> VerificationResult:
    base_name = f"{model_path.stem}__{property_path.stem}"
    lps_path = model_path.with_name(f"{base_name}.lps")
    pbes_path = model_path.with_name(f"{base_name}.pbes")

    for tool in ("mcrl22lps", "lps2pbes", "pbes2bool"):
        require_tool(tool)

    lps_result = run_command(["mcrl22lps", str(model_path), str(lps_path)], repo_root)
    if lps_result.returncode != 0:
        detail = (lps_result.stderr or lps_result.stdout).strip()
        return VerificationResult(property_path.name, False, f"mcrl22lps failed:\n{detail}")

    pbes_result = run_command(
        ["lps2pbes", "-f", str(property_path), str(lps_path), str(pbes_path)],
        repo_root,
    )
    if pbes_result.returncode != 0:
        detail = (pbes_result.stderr or pbes_result.stdout).strip()
        return VerificationResult(property_path.name, False, f"lps2pbes failed:\n{detail}")

    bool_result = run_command(["pbes2bool", str(pbes_path)], repo_root)
    if bool_result.returncode != 0:
        detail = (bool_result.stderr or bool_result.stdout).strip()
        return VerificationResult(property_path.name, False, f"pbes2bool failed:\n{detail}")

    output = (bool_result.stdout or bool_result.stderr).strip()
    passed = "true" in output.lower() and "false" not in output.lower()

    if not keep_artifacts:
        for artifact in (lps_path, pbes_path):
            artifact.unlink(missing_ok=True)

    return VerificationResult(property_path.name, passed, output)


def main() -> int:
    args = parse_args()
    repo_root = resolve_repo_root()

    try:
        message_path = resolve_message_path(repo_root, args.message)
        property_paths = resolve_property_paths(repo_root, args.properties, message_path)
        if not property_paths:
            raise FileNotFoundError("No .mcf properties found under the properties directory.")

        model_path = build_model(repo_root, message_path)
        print(f"Built model: {model_path}")

        results = [
            verify_property(repo_root, model_path, property_path, args.keep_artifacts)
            for property_path in property_paths
        ]
    except FileNotFoundError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # pragma: no cover - defensive CLI guard
        print(f"Unexpected error: {exc}", file=sys.stderr)
        return 1

    failed = False
    for result in results:
        status = "PASS" if result.passed else "FAIL"
        print(f"[{status}] {result.property_name}")
        print(result.detail)
        print()
        failed = failed or not result.passed

    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
