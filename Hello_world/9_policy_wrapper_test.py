# -*- coding: utf-8 -*-
"""
10_policy_wrapper.py
====================
方式二：通过"包装"（装饰器模式）给任意后端加目录保护策略。

与方式一（继承）的区别：
    方式一的 GuardedBackend 绑死在 FilesystemBackend 上，换一种后端就得重写。
    方式二的 PolicyWrapper 不继承任何具体后端，而是"包住"一个已有后端实例：
    所有请求先经过包装器，只读操作原样转发，写操作先检查再转发。
    今天包 FilesystemBackend，明天包 StoreBackend 或沙箱后端，
    包装器本身一行都不用改。

路径约定（与方式一相同）：
    后端使用 POSIX 虚拟路径，相对路径从虚拟根目录解析；
    deny_prefixes 表示要保护的目录及其全部后代。
"""

from pathlib import PurePosixPath  # 纯路径对象：只做路径运算，不碰真实磁盘

from deepagents.backends.protocol import (
    BackendProtocol,   # 后端协议：定义了 ls/read/grep/glob/write/edit/delete 的统一接口
    WriteResult, EditResult, DeleteResult,
)


# ============================================================
# 第一部分：公共的路径检查函数（与方式一完全相同）
# ============================================================

def policy_path(path: str) -> PurePosixPath:
    """统一虚拟路径的起始斜杠、重复斜杠、`.` 和末尾斜杠。

    例如：
        "policies/"   -> /policies
        "/a//b/./c"   -> /a/b/c

    若路径中包含 ".."（试图跳出目录），直接抛 ValueError 拒绝，
    防止有人用 "/policies/../notes" 之类的路径绕过检查。
    """
    normalized = PurePosixPath("/" + path.lstrip("/"))
    if ".." in normalized.parts:
        raise ValueError("策略路径不能包含 '..'")
    return normalized


def denied_by_directory(
    path: str, protected_dirs: list[PurePosixPath], *, deleting: bool = False
) -> bool:
    """判断 path 是否应被保护策略拒绝。

    正向检查（所有操作都做）：
        path 等于某个受保护目录、或是它的后代 -> 拒绝。
        is_relative_to() 按目录层级比较，且包含路径相等的情况，
        所以 /policies 和 /policies/rules.txt 都受保护，
        而 /policies-copy 不会被误拦。

    反向检查（仅删除操作，deleting=True 时）：
        删除目录会递归影响后代。若待删除的 path 本身是受保护目录的"祖先"
        （例如保护 /workspace/policies 时却要删除 /workspace），
        也应在调用底层删除前拒绝整次操作。

    路径非法（含 ".."）时宁可错杀：直接返回 True。
    """
    try:
        target = policy_path(path)
    except ValueError:
        return True
    return any(
        target.is_relative_to(directory)              # 正向：目标在受保护目录之内
        or (deleting and directory.is_relative_to(target))  # 反向：目标是受保护目录的祖先
        for directory in protected_dirs
    )


# ============================================================
# 第二部分：方式二 —— 通用包装器，包住任意遵循协议的后端
# ============================================================

class PolicyWrapper(BackendProtocol):
    """目录保护包装器，可套在任何遵循 BackendProtocol 的后端外面。

    用法：
        inner = FilesystemBackend(virtual_mode=True)   # 或任何其他后端
        backend = PolicyWrapper(inner, deny_prefixes=["/policies"])

    之后把 backend 当作普通后端使用即可（比如传给 Agent 的 backend= 参数），
    检查逻辑对使用者完全透明。
    """

    def __init__(self, inner: BackendProtocol, deny_prefixes: list[str]):
        # inner：被包装的真实后端，所有放行后的操作最终都转发给它执行
        self.inner = inner
        # 把保护名单里的字符串路径规范化成 PurePosixPath，存好备用
        self.protected_dirs = [policy_path(p) for p in deny_prefixes]

    def _deny(self, path: str, *, deleting: bool = False) -> bool:
        """内部小工具：检查 path 是否命中保护名单（带下划线表示仅供内部使用）。"""
        return denied_by_directory(path, self.protected_dirs, deleting=deleting)

    # ---------- 只读操作：不做任何拦截，原样转发给 inner ----------

    def ls(self, path):
        return self.inner.ls(path)

    def read(self, file_path, offset=0, limit=2000):
        return self.inner.read(file_path, offset=offset, limit=limit)

    def grep(self, pattern, path=None, glob=None):
        return self.inner.grep(pattern, path, glob)

    def glob(self, pattern, path="/"):
        return self.inner.glob(pattern, path)

    # ---------- 写操作：先检查，命中则返回错误，未命中才转发 ----------

    def write(self, file_path: str, content: str) -> WriteResult:
        """写入前先检查；命中保护名单则返回错误，不转发给 inner。"""
        if self._deny(file_path):
            return WriteResult(error=f"写入被拒绝：{file_path}")
        return self.inner.write(file_path, content)

    def edit(self, file_path: str, old_string: str, new_string: str,
             replace_all: bool = False) -> EditResult:
        """编辑前先检查；命中保护名单则返回错误，不转发给 inner。"""
        if self._deny(file_path):
            return EditResult(error=f"编辑被拒绝：{file_path}")
        return self.inner.edit(file_path, old_string, new_string, replace_all)

    def delete(self, file_path: str) -> DeleteResult:
        """删除前先检查（含反向祖先检查）；命中则返回错误，不转发给 inner。"""
        if self._deny(file_path, deleting=True):
            return DeleteResult(error=f"删除被拒绝：{file_path}")
        return self.inner.delete(file_path)


# ============================================================
# 第三部分：自测代码
# 只有直接运行本文件时才执行；被别的文件 import 时不执行。
# ============================================================

if __name__ == "__main__":
    from deepagents.backends.filesystem import FilesystemBackend

    # 先创建一个真实后端作为"内核"，再用包装器把它包起来
    inner = FilesystemBackend(virtual_mode=True)
    backend = PolicyWrapper(inner, deny_prefixes=["/policies"])

    # 预期：error 有值，path 为 None —— 在包装器层就被拦下，inner 完全没收到请求
    print("--- 写受保护目录，应被拒绝 ---")
    print(backend.write("/policies/rules.txt", "x"))

    # 预期：error 为 None，path 有值 —— 检查通过，转发给 inner 真实执行（会写入磁盘）
    print("--- 写普通目录，应成功 ---")
    print(backend.write("/notes/todo.txt", "hello"))
