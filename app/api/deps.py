import ipaddress
import uuid
from collections.abc import AsyncIterator, Callable, Coroutine
from typing import Annotated, Any, Literal

from fastapi import Depends, Request, Response
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.exceptions import AuthenticationError, PermissionDeniedError
from app.core.security import InvalidTokenError, decode_token
from app.db.session import apply_public_statement_timeout, get_db
from app.models.user import STAFF_ROLES, User, UserRole
from app.services import refresh_token_service

oauth2_scheme = OAuth2PasswordBearer(tokenUrl=f"{settings.api_v1_prefix}/auth/login")
oauth2_scheme_optional = OAuth2PasswordBearer(
    tokenUrl=f"{settings.api_v1_prefix}/auth/login",
    auto_error=False,
)

DbSession = Annotated[AsyncSession, Depends(get_db)]


async def get_public_db(db: DbSession) -> AsyncIterator[AsyncSession]:
    await apply_public_statement_timeout(db)
    yield db


PublicDbSession = Annotated[AsyncSession, Depends(get_public_db)]


async def get_current_user(
    db: DbSession,
    token: Annotated[str, Depends(oauth2_scheme)],
) -> User:
    try:
        payload = decode_token(token, expected_type="access")
        user_id = uuid.UUID(payload["sub"])
        # Tokens minted before session binding carry no sid; they are refused (fail closed).
        session_id = uuid.UUID(str(payload["sid"]))
    except (InvalidTokenError, ValueError, KeyError) as exc:
        raise AuthenticationError("Could not validate credentials") from exc

    if not await refresh_token_service.session_is_live(db, session_id, user_id):
        raise AuthenticationError("Could not validate credentials")

    user = await db.get(User, user_id)
    if user is None or not user.is_active:
        raise AuthenticationError("Could not validate credentials")
    return user


CurrentUser = Annotated[User, Depends(get_current_user)]


async def get_optional_user(
    db: DbSession,
    token: Annotated[str | None, Depends(oauth2_scheme_optional)],
) -> User | None:
    """A missing token is a guest. A present but invalid token is still rejected."""
    if not token:
        return None
    return await get_current_user(db, token)


OptionalUser = Annotated[User | None, Depends(get_optional_user)]

# Higher roles inherit everything the roles below them can do.
ROLE_RANK: dict[str, int] = {
    UserRole.CUSTOMER.value: -1,
    UserRole.DROPSHIPPER.value: -1,
    UserRole.VIEWER.value: 0,
    UserRole.EDITOR.value: 1,
    UserRole.SUPERADMIN.value: 2,
}


def require_role(
    minimum: UserRole,
) -> Callable[[DbSession, User], Coroutine[Any, Any, User]]:
    async def dependency(db: DbSession, user: CurrentUser) -> User:
        from app.services import permission_service

        if minimum in STAFF_ROLES:
            if not await permission_service.role_has_admin_access(db, user.role):
                raise PermissionDeniedError("Admin access is restricted to staff accounts")
            if minimum == UserRole.VIEWER:
                # Any staff role (system or custom with admin_access=True) satisfies viewer floor.
                return user
        if ROLE_RANK.get(str(user.role), -99) < ROLE_RANK[minimum.value]:
            raise PermissionDeniedError(f"This action requires the {minimum.value} role")
        return user

    return dependency


require_viewer = require_role(UserRole.VIEWER)
require_editor = require_role(UserRole.EDITOR)
require_superadmin = require_role(UserRole.SUPERADMIN)

RequireViewer = Annotated[User, Depends(require_viewer)]
RequireEditor = Annotated[User, Depends(require_editor)]
RequireSuperadmin = Annotated[User, Depends(require_superadmin)]


async def require_approved_dropshipper(db: DbSession, user: CurrentUser) -> User:
    """Allow only active users with an approved (non-suspended) DropshipperProfile."""
    from sqlalchemy import select

    from app.models.dropshipping import DropshipperProfile, DropshipperStatus

    profile = await db.scalar(
        select(DropshipperProfile).where(DropshipperProfile.user_id == user.id)
    )
    if profile is None:
        raise PermissionDeniedError("Dropshipper partner account is required")
    if profile.status == DropshipperStatus.SUSPENDED.value:
        raise PermissionDeniedError("Your dropshipper account is suspended")
    if profile.status != DropshipperStatus.APPROVED.value:
        raise PermissionDeniedError("Your dropshipper application is not approved yet")
    return user


RequireApprovedDropshipper = Annotated[User, Depends(require_approved_dropshipper)]

# These modules were ``require_editor`` on every method, including GET.
# A built-in viewer with only ``read_only`` still gets 403. ``editor`` and
# above keep read access. Granting the viewer ``read_write`` or ``full`` opens
# the module. ``GET /admin/orders/new`` and the customer phone report
# (including the courier refresh) opt out via ``viewer_read=True``.
_VIEWER_PROTECTED_MODULES = frozenset(
    {"dashboard", "products", "inquiries", "cms", "cart", "orders"}
)


def _level_for_actor(
    user: User,
    module_key: str,
    level: Literal["read", "write", "full"],
    *,
    viewer_read: bool,
) -> Literal["read", "write", "full"]:
    if (
        viewer_read
        or level != "read"
        or str(user.role) != UserRole.VIEWER.value
        or module_key not in _VIEWER_PROTECTED_MODULES
    ):
        return level
    return "write"


def require_module_access(
    module_key: str,
    level: Literal["read", "write", "full"],
    *,
    viewer_read: bool = False,
) -> Callable[[DbSession, User], Coroutine[Any, Any, User]]:
    """Enforce dynamic DB-backed module access for staff accounts.

    - ``superadmin`` always passes.
    - Non-staff accounts (``admin_access=False``, e.g. ``customer``) are always denied (403).
    - Editable system & custom staff roles are checked against their live ``role_permissions``.
    - On ``_VIEWER_PROTECTED_MODULES``, the built-in ``viewer`` role needs ``write``
      even when ``level`` is ``read``, unless ``viewer_read`` is set.
    """

    async def dependency(db: DbSession, user: CurrentUser) -> User:
        if user.role == UserRole.SUPERADMIN:
            return user

        from app.services import permission_service

        if not await permission_service.role_has_admin_access(db, user.role):
            raise PermissionDeniedError("Admin access is restricted to staff accounts")

        needed = _level_for_actor(user, module_key, level, viewer_read=viewer_read)
        perms = await permission_service.get_role_permissions_map(db, user.role)
        if not permission_service.has_module_access(perms, module_key, needed):
            raise PermissionDeniedError(
                f"Insufficient permissions for module '{module_key}' (requires {needed} access)"
            )
        return user

    return dependency


def require_module_for_method(
    module_key: str,
) -> Callable[[Request, DbSession, User], Coroutine[Any, Any, User]]:
    """Router-level dynamic permission guard: GET/HEAD require 'read', writes require 'write'.

    Protected modules still require ``write`` from the built-in viewer on GET.
    """

    async def dependency(request: Request, db: DbSession, user: CurrentUser) -> User:
        if user.role == UserRole.SUPERADMIN:
            return user

        from app.services import permission_service

        if not await permission_service.role_has_admin_access(db, user.role):
            raise PermissionDeniedError("Admin access is restricted to staff accounts")

        level: Literal["read", "write"] = (
            "read" if request.method.upper() in {"GET", "HEAD", "OPTIONS"} else "write"
        )
        needed = _level_for_actor(user, module_key, level, viewer_read=False)
        perms = await permission_service.get_role_permissions_map(db, user.role)
        if not permission_service.has_module_access(perms, module_key, needed):
            raise PermissionDeniedError(
                f"Insufficient permissions for module '{module_key}' (requires {needed} access)"
            )
        return user

    return dependency


def no_store(response: Response) -> None:
    """Keep private responses out of shared caches.

    Admin, cart, and order routes use this. Public CMS reads under ``/home``
    and ``/pages`` are uncached for now. A later cache is only those public
    GETs, for 30 seconds or with an ETag. Do not put that cache on these routes.
    """
    response.headers["Cache-Control"] = "no-store"


def client_ip(request: Request) -> str | None:
    """Return the caller address.

    Forwarded headers count only when the socket peer is a trusted proxy.
    A proxy that appends the connecting address cannot be fooled by a fake
    address placed at the front of ``X-Forwarded-For``.
    """
    peer = _parse_ip(request.client.host) if request.client is not None else None
    if peer is None:
        return request.client.host if request.client is not None else None
    if not _is_trusted(peer):
        return str(peer)

    chain = _forwarded_chain(request)
    seen_by_proxy = _nearest_untrusted(chain)
    cloudflare = _parse_ip(request.headers.get("cf-connecting-ip") or "")
    cloudflare_agrees = seen_by_proxy is None or cloudflare == seen_by_proxy
    if cloudflare is not None and not _is_trusted(cloudflare) and cloudflare_agrees:
        return str(cloudflare)
    if seen_by_proxy is not None:
        return str(seen_by_proxy)
    return str(peer)


def _parse_ip(value: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address(value.strip())
    except ValueError:
        return None


def _trusted_networks() -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
    for item in settings.trusted_proxies:
        try:
            network = ipaddress.ip_network(item.strip(), strict=False)
        except ValueError:
            continue
        if network.prefixlen == 0:
            continue
        networks.append(network)
    return networks


def _is_trusted(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return any(address in network for network in _trusted_networks())


def _forwarded_chain(
    request: Request,
) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    raw = request.headers.get("x-forwarded-for") or ""
    return [parsed for part in raw.split(",") if (parsed := _parse_ip(part)) is not None]


def _nearest_untrusted(
    chain: list[ipaddress.IPv4Address | ipaddress.IPv6Address],
) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    for hop in reversed(chain):
        if not _is_trusted(hop):
            return hop
    return None


_WRITES = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_SPECIFIC_UPDATES = frozenset({"products", "orders"})


async def audit_admin_write(
    request: Request, db: DbSession, user: CurrentUser
) -> AsyncIterator[None]:
    """Record every successful admin write (products, delivery, CMS) in the audit log.

    Runs after the endpoint returned without error; a failed write raises at ``yield``
    and is not recorded. Specific events (price, stock, order status) are kept as well.
    """
    from app.services import audit_service

    actor_id = user.id  # read now: the endpoint's commit expires loaded rows
    yield
    if request.method not in _WRITES:
        return
    prefix = f"{settings.api_v1_prefix}/admin/"
    path = request.url.path
    section = path.removeprefix(prefix)
    if request.method == "PATCH" and section.split("/")[0] in _SPECIFIC_UPDATES:
        return  # these record field-level events (price, stock, order status) themselves
    target_type = "/".join(
        part for part in section.split("/") if part not in request.path_params.values()
    )[:32]
    target_id = ",".join(str(value) for value in request.path_params.values()) or "-"
    await audit_service.record(
        db,
        actor_id=actor_id,
        action="ADMIN_WRITE",
        target_type=target_type or "admin",
        target_id=target_id[:64],
        metadata={"method": request.method, "path": path},
    )
    await db.commit()
