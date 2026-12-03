"""由 CodeGraph 结构边派生接口方法到实现方法的只读邻接。"""
from __future__ import annotations

from collections.abc import Iterable, Sequence


_CALLABLE_KINDS = ("function", "method")
_QUERY_CHUNK = 400


def interface_dispatch_targets(conn, method_id: str) -> list[str]:
    """按一个接口方法 ID 惰性解析实现方法；歧义时失败关闭。"""
    return interface_dispatch_targets_many(conn, [method_id]).get(method_id, [])


def interface_dispatch_targets_many(
    conn,
    method_ids: Iterable[str],
) -> dict[str, list[str]]:
    """批量解析接口方法分派，只读取给定方法涉及的 ``contains/implements`` 边。

    精确 trace 使用本入口，避免为两点路径扫描整个仓库。签名优先；签名缺失时仍只在
    接口同名成员唯一且实现侧同名成员唯一时连接。
    """
    requested = list(dict.fromkeys(str(method_id) for method_id in method_ids if method_id))
    if not requested:
        return {}
    columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(nodes)")}
    signature_column = "method.signature" if "signature" in columns else "NULL"
    relations: list[tuple[str, str, str, str, str]] = []
    for chunk in _chunks(requested):
        placeholders = ",".join("?" for _ in chunk)
        relations.extend(
            (
                str(method_id),
                str(name),
                _norm_signature(signature),
                str(interface_owner),
                str(implementation_owner),
            )
            for method_id, name, signature, interface_owner, implementation_owner
            in conn.execute(
                "SELECT member.target, method.name, "
                f"{signature_column}, member.source, implementation.source "
                "FROM edges AS member "
                "JOIN nodes AS method ON method.id = member.target "
                "JOIN edges AS implementation "
                "ON implementation.target = member.source "
                "AND implementation.kind = 'implements' "
                f"WHERE member.kind = 'contains' AND member.target IN ({placeholders}) "
                "ORDER BY member.target, member.source, implementation.source",
                chunk,
            )
        )

    result: dict[str, list[str]] = {}
    interface_counts: dict[tuple[str, str], int] = {}
    implementation_members: dict[tuple[str, str], list[tuple[str, str]]] = {}
    for method_id, name, signature, interface_owner, implementation_owner in relations:
        interface_key = (interface_owner, name)
        if interface_key not in interface_counts:
            interface_counts[interface_key] = _member_name_count(
                conn,
                interface_owner,
                name,
            )
        implementation_key = (implementation_owner, name)
        if implementation_key not in implementation_members:
            implementation_members[implementation_key] = _implementation_candidates(
                conn,
                implementation_owner,
                name,
                has_signature="signature" in columns,
            )
        target = _select_dispatch_target(
            implementation_members[implementation_key],
            signature=signature,
            interface_name_is_unique=interface_counts[interface_key] == 1,
        )
        if target is not None and target not in result.setdefault(method_id, []):
            result[method_id].append(target)
    return result


def _member_name_count(conn, owner_id: str, name: str) -> int:
    row = conn.execute(
        "SELECT COUNT(DISTINCT node.id) FROM edges AS edge "
        "JOIN nodes AS node ON node.id = edge.target "
        "WHERE edge.kind = 'contains' AND edge.source = ? "
        "AND node.kind IN ('function', 'method') AND node.name = ?",
        (owner_id, name),
    ).fetchone()
    return int(row[0]) if row is not None else 0


def _implementation_candidates(
    conn,
    owner_id: str,
    name: str,
    *,
    has_signature: bool,
) -> list[tuple[str, str]]:
    signature_column = "node.signature" if has_signature else "NULL"
    rows = conn.execute(
        "SELECT DISTINCT node.id, "
        f"{signature_column} FROM edges AS edge "
        "JOIN nodes AS node ON node.id = edge.target "
        "WHERE edge.kind = 'contains' AND edge.source = ? "
        "AND node.kind IN ('function', 'method') AND node.name = ? "
        "ORDER BY node.id",
        (owner_id, name),
    )
    return [(str(method_id), _norm_signature(signature)) for method_id, signature in rows]


def _chunks(values: list[str]) -> Iterable[list[str]]:
    for index in range(0, len(values), _QUERY_CHUNK):
        yield values[index:index + _QUERY_CHUNK]


def add_interface_dispatch_edges(
    conn,
    adjacency: dict[str, list[str]],
) -> set[tuple[str, str]]:
    """组合 ``implements + contains``，补充接口方法分派并返回派生边集合。

    不解析源码，也不写回 CodeGraph。优先按签名消歧；签名不可用时，仅在双方同名方法
    都唯一时连接。
    """
    columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(nodes)")}
    signature_column = "node.signature" if "signature" in columns else "NULL"
    members: dict[str, list[tuple[str, str, str]]] = {}
    for owner, method_id, name, signature in conn.execute(
        "SELECT edge.source, node.id, node.name, "
        f"{signature_column} FROM edges AS edge "
        "JOIN nodes AS node ON node.id = edge.target "
        "WHERE edge.kind = 'contains' AND node.kind IN ('function', 'method')"
    ):
        members.setdefault(str(owner), []).append(
            (str(method_id), str(name), _norm_signature(signature))
        )

    derived: set[tuple[str, str]] = set()
    for implementation, interface in conn.execute(
        "SELECT source, target FROM edges WHERE kind = 'implements'"
    ):
        interface_members = members.get(str(interface), ())
        implementation_members = members.get(str(implementation), ())
        if not interface_members or not implementation_members:
            continue

        impl_by_name: dict[str, list[tuple[str, str]]] = {}
        iface_name_counts: dict[str, int] = {}
        for method_id, name, signature in implementation_members:
            impl_by_name.setdefault(name, []).append((method_id, signature))
        for _, name, _ in interface_members:
            iface_name_counts[name] = iface_name_counts.get(name, 0) + 1

        for interface_method, name, signature in interface_members:
            target = _select_dispatch_target(
                impl_by_name.get(name, ()),
                signature=signature,
                interface_name_is_unique=iface_name_counts[name] == 1,
            )
            edge = (interface_method, target) if target is not None else None
            if edge is not None:
                derived.add(edge)
                if target not in adjacency.setdefault(interface_method, []):
                    adjacency[interface_method].append(target)
    return derived


def _select_dispatch_target(
    candidates: Sequence[tuple[str, str]],
    *,
    signature: str,
    interface_name_is_unique: bool,
) -> str | None:
    if signature:
        exact = [method_id for method_id, candidate_sig in candidates
                 if candidate_sig == signature]
        if len(exact) == 1:
            return exact[0]
    if interface_name_is_unique and len(candidates) == 1:
        return candidates[0][0]
    return None


def _norm_signature(signature: str | None) -> str:
    return " ".join(signature.split()) if signature else ""


__all__ = [
    "add_interface_dispatch_edges",
    "interface_dispatch_targets",
    "interface_dispatch_targets_many",
]
