# -*- coding: utf-8 -*-
"""
9_guarded_backend.py
====================
方式一：通过"继承"给 FilesystemBackend 加目录保护策略。

核心思路：
    Agent 对文件的所有写操作（write / edit / delete）都会经过后端（Backend）。
    我们继承现有的 FilesystemBackend，重写这三个方法：
    每次操作前先检查目标路径是否落在受保护目录里，
    命中就直接返回错误结果（不真正执行），未命中才交给父类正常执行。

路径约定：
    后端使用 POSIX 虚拟路径（Agent 看到的逻辑路径，不代表真实磁盘路径），
    相对路径从虚拟根目录解析；deny_prefixes 表示要保护的目录及其全部后代。
"""

from pathlib import PurePosixPath  # 纯路径对象：只做路径运算，不碰真实磁盘

from deepagents.backends.filesystem import FilesystemBackend
from deepagents.backends.protocol import WriteResult, EditResult, DeleteResult


# ============================================================
# 第一部分：公共的路径检查函数（两种后端方式共用）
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
# 第二部分：方式一 —— 继承现有后端，重写三个写操作方法
# ============================================================

class GuardedBackend(FilesystemBackend):
    """带目录保护策略的本地磁盘后端。

    用法：
        backend = GuardedBackend(
            deny_prefixes=["/policies"],   # 要保护的目录（含全部后代）
            virtual_mode=True,             # 按约定使用虚拟路径模式
        )

    只读操作（ls / read / grep / glob）不拦截，完全沿用父类逻辑。
    """

    def __init__(self, *, deny_prefixes: list[str], **kwargs):
        # 先把父类需要的参数（如 virtual_mode、root_dir）原样传上去
        super().__init__(**kwargs)
        # 把保护名单里的字符串路径规范化成 PurePosixPath，存好备用
        self.protected_dirs = [policy_path(p) for p in deny_prefixes]

    def write(self, file_path: str, content: str) -> WriteResult:
        """写入前先检查；命中保护名单则返回错误，不真正写入。"""
        if denied_by_directory(file_path, self.protected_dirs):
            return WriteResult(error=f"写入被拒绝：{file_path}")
        return super().write(file_path, content)  # 未命中 -> 走父类正常逻辑

    def edit(self, file_path: str, old_string: str, new_string: str,
             replace_all: bool = False) -> EditResult:
        """编辑前先检查；命中保护名单则返回错误，不真正编辑。"""
        if denied_by_directory(file_path, self.protected_dirs):
            return EditResult(error=f"编辑被拒绝：{file_path}")
        return super().edit(file_path, old_string, new_string, replace_all)

    def delete(self, file_path: str) -> DeleteResult:
        """删除前先检查（含反向祖先检查）；命中则返回错误，不真正删除。"""
        if denied_by_directory(file_path, self.protected_dirs, deleting=True):
            return DeleteResult(error=f"删除被拒绝：{file_path}")
        return super().delete(file_path)


# ============================================================
# 第三部分：自测代码
# 只有直接运行本文件时才执行；被别的文件 import 时不执行。
# ============================================================

if __name__ == "__main__":
    backend = GuardedBackend(
        deny_prefixes=["/policies"],
        virtual_mode=True,
    )

    # 预期：error 有值，path 为 None —— 写入被拦截，未真正执行
    print("--- 写受保护目录，应被拒绝 ---")
    print(backend.write("/policies/rules.txt", "x"))

    # 预期：error 为 None，path 有值 —— 正常放行（会真实写入磁盘）
    print("--- 写普通目录，应成功 ---")
    print(backend.write("/notes/todo.txt", "hello"))

    # 预期：被反向检查拦截 —— "/" 是 "/policies" 的祖先，删除它会连带删掉受保护内容
    print("--- 删受保护目录的祖先，应被拒绝 ---")
    print(backend.delete("/"))
