"""可选依赖探测与白名单清单（纯 stdlib 横切工具，零业务依赖）。

从 `capabilities.py` 拆出本模块，打破 `config` / `log_capture` / `extras` 与高层
`detect_pipeline(Config)` 之间的环依赖：依赖探测不依赖 `Config`，只依赖 stdlib。
"""

from __future__ import annotations

import importlib.metadata
import importlib.util
from dataclasses import dataclass
from typing import Any

# ── 依赖探测（唯一实现）─────────────────────────────────────────


def module_available(name: str) -> bool:
    """模块是否可被 import。

    唯一实现：`config`、`capabilities`、`extras` 与组合根均委派至此，
    保证「是否安装」的判断只有一处逻辑。
    """
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


# ── Milvus Lite 运行时就绪度（唯一真相源）─────────────────────────

MILVUS_IMPORT_NAME = "pymilvus"
MILVUS_LITE_IMPORT_NAME = "milvus_lite"

MILVUS_PIP_SPEC = "pymilvus[milvus_lite]>=2.6,<3.0"
# 下限 3.2.2：从这版起 HNSW 的 ef 才交到索引（3.1.1 一律用 faiss 默认 16，P37）。
MILVUS_LITE_PIP_SPEC = "milvus-lite>=3.2.2,<4.0"

_MILVUS_REINSTALL_HINT = (
    "Click “Install” on the data flow page to install the core dependencies, then restart the "
    "service."
)


def milvus_runtime_status() -> dict[str, Any]:
    """返回 Milvus Lite 的真实可用状态、缺失项与修复建议。"""
    has_pymilvus = module_available(MILVUS_IMPORT_NAME)
    has_lite = module_available(MILVUS_LITE_IMPORT_NAME)

    if has_pymilvus and has_lite:
        return {
            "ready": True,
            "missing": "",
            "pymilvus_installed": True,
            "milvus_lite_installed": True,
            "hint": "",
        }

    if not has_pymilvus:
        missing = MILVUS_IMPORT_NAME
        hint = f"pymilvus is not installed. {_MILVUS_REINSTALL_HINT}"
    else:
        missing = MILVUS_LITE_IMPORT_NAME
        hint = (
            "pymilvus is installed but milvus-lite (the actual local vector store runtime) is "
            "missing: the milvus_lite extra of pymilvus carries an outdated win32 exclusion "
            f"marker, so pip silently skips it on Windows. {_MILVUS_REINSTALL_HINT}"
        )

    return {
        "ready": False,
        "missing": missing,
        "pymilvus_installed": has_pymilvus,
        "milvus_lite_installed": has_lite,
        "hint": hint,
    }


_MILVUS_LOCK_HINT = (
    "The Milvus data folder is still held by a service; the holder may be another Knowledge "
    "Arch backend that is still running. Quit the app completely (including the tray) and "
    "start it again; restarting only the service may not release the old one. If it still "
    "fails, check for duplicate processes, folder permissions or security software. Do not "
    "delete the lock file or the vector data folder."
)


def milvus_lock_error_hint(text: str) -> str | None:
    """若异常/日志文本指向 Milvus 数据目录被占用，返回可执行提示；否则 None。"""
    lowered = text.lower()
    if "datadirlockederror" in lowered or "another process holds the lock" in lowered:
        return _MILVUS_LOCK_HINT
    return None


def _installed_version(dist_name: str) -> str | None:
    """返回已安装发行包的版本号；未安装返回 None。"""
    try:
        return importlib.metadata.version(dist_name)
    except importlib.metadata.PackageNotFoundError:
        return None
    except Exception:
        return None


# ── 可选依赖清单（与 requirements-additional.txt 同源）──────────────


@dataclass(frozen=True)
class OptionalDependency:
    """一个可选功能依赖的元数据。"""

    key: str
    import_name: str
    dist_name: str
    pip_spec: str
    feature: str
    stages: tuple[str, ...]
    required: bool = False
    companion_specs: tuple[str, ...] = ()
    installer_args: tuple[str, ...] = ()
    component: bool = True

    @property
    def install_specs(self) -> tuple[str, ...]:
        """实际交给 pip 的全部规格（主规格 + 附加规格）。"""
        return (self.pip_spec, *self.companion_specs)


OPTIONAL_DEPENDENCIES: tuple[OptionalDependency, ...] = (
    OptionalDependency(
        key="local_embedding",
        import_name="sentence_transformers",
        dist_name="sentence-transformers",
        pip_spec="sentence-transformers>=3,<6",
        feature="local_embedding",
        stages=("embedding", "ask"),
        companion_specs=("torch",),
        installer_args=("--torch-backend", "auto"),
    ),
    OptionalDependency(
        key="milvus",
        import_name="pymilvus",
        dist_name="pymilvus",
        pip_spec=MILVUS_PIP_SPEC,
        feature="milvus",
        stages=("vector_store", "retrieval"),
        required=True,
        companion_specs=(MILVUS_LITE_PIP_SPEC,),
        component=False,
    ),
    OptionalDependency(
        key="lightrag",
        import_name="lightrag",
        dist_name="lightrag-hku",
        pip_spec="lightrag-hku>=1.5.0rc1,<2.0.0",
        feature="lightrag",
        stages=("graph",),
    ),
    OptionalDependency(
        key="r2",
        import_name="boto3",
        dist_name="boto3",
        pip_spec="boto3",
        feature="r2",
        stages=("sync",),
    ),
)

ALLOWED_INSTALL_SPECS: frozenset[str] = frozenset(dep.pip_spec for dep in OPTIONAL_DEPENDENCIES)
_SPEC_BY_KEY: dict[str, str] = {dep.key: dep.pip_spec for dep in OPTIONAL_DEPENDENCIES}


def resolve_install_spec(package: str) -> str:
    """把前端传入的「依赖 key 或 pip 规格」解析为白名单内的安装规格。"""
    if package in _SPEC_BY_KEY:
        return _SPEC_BY_KEY[package]
    if package in ALLOWED_INSTALL_SPECS:
        return package
    raise ValueError(f"package is not in the optional-dependency allowlist: {package!r}")


def resolve_dependency(package: str) -> OptionalDependency:
    """依赖 key 或主规格 → 白名单内的 OptionalDependency；不在白名单抛 ValueError。"""
    spec = resolve_install_spec(package)
    for dep in OPTIONAL_DEPENDENCIES:
        if dep.pip_spec == spec:
            return dep
    raise ValueError(f"package is not in the optional-dependency allowlist: {package!r}")


def resolve_install_specs(package: str) -> tuple[str, ...]:
    """解析出「实际要交给 pip 的全部规格」（主规格 + 必需的附加规格）。"""
    spec = resolve_install_spec(package)
    for dep in OPTIONAL_DEPENDENCIES:
        if dep.pip_spec == spec:
            return dep.install_specs
    return (spec,)


def dependency_statuses() -> list[dict[str, Any]]:
    """返回每个可选依赖的安装状态，供依赖管理面板渲染。"""
    statuses: list[dict[str, Any]] = []
    for dep in OPTIONAL_DEPENDENCIES:
        installed = module_available(dep.import_name)
        runtime_ready = installed
        runtime_hint = ""
        if dep.key == "milvus":
            runtime = milvus_runtime_status()
            runtime_ready = bool(runtime["ready"])
            runtime_hint = str(runtime["hint"])
        statuses.append(
            {
                "key": dep.key,
                "import_name": dep.import_name,
                "dist_name": dep.dist_name,
                "pip_spec": dep.pip_spec,
                "feature": dep.feature,
                "stages": list(dep.stages),
                "required": dep.required,
                "component": dep.component,
                "installed": installed,
                "runtime_ready": runtime_ready,
                "runtime_hint": runtime_hint,
                "version": _installed_version(dep.dist_name),
            }
        )
    return statuses


__all__ = [
    "ALLOWED_INSTALL_SPECS",
    "MILVUS_IMPORT_NAME",
    "MILVUS_LITE_IMPORT_NAME",
    "MILVUS_LITE_PIP_SPEC",
    "MILVUS_PIP_SPEC",
    "OPTIONAL_DEPENDENCIES",
    "OptionalDependency",
    "dependency_statuses",
    "milvus_lock_error_hint",
    "milvus_runtime_status",
    "module_available",
    "resolve_dependency",
    "resolve_install_spec",
    "resolve_install_specs",
]
