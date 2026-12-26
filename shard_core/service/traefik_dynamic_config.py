from dataclasses import dataclass
from typing import List

from shard_core.data_model import traefik_dyn_config as t
from shard_core.data_model.app_meta import (
    InstalledApp,
    EntrypointPort,
    Entrypoint,
    AppMeta,
)
from shard_core.data_model.identity import SafeIdentity
from shard_core.settings import settings


@dataclass
class AppInfo:
    app_meta: AppMeta
    installed_app: InstalledApp


def compile_config(apps: List[AppInfo], portal: SafeIdentity) -> t.Model:
    model = t.Model()
    _add_http_section(model, portal)
    _add_tcp_section(model, portal)
    for app_info in apps:
        for ep in app_info.app_meta.entrypoints:
            _add_router(model, ep, app_info.installed_app, portal)
            _add_service(model, ep, app_info.installed_app)

    # this is needed because traefik cannot handle empty yaml objects here
    if not model.tcp.routers:
        del model.tcp.routers
    if not model.tcp.services:
        del model.tcp.services
    if not model.tcp.model_dump():
        del model.tcp

    return model


def _add_http_section(model: t.Model, portal: SafeIdentity):
    http_entrypoint = "http" if _disable_ssl() else "https"
    _routers = {
        "shard_core_public": t.HttpRouter(
            rule="PathPrefix(`/core/public`)",
            entryPoints=[http_entrypoint],
            service="shard_core",
            middlewares=["strip", "auth-public"],
            tls=make_http_cert_resolver(portal),
        ),
        "shard_core_private": t.HttpRouter(
            rule="PathPrefix(`/core/protected`)",
            entryPoints=[http_entrypoint],
            service="shard_core",
            middlewares=["strip", "auth-private"],
            tls=make_http_cert_resolver(portal),
        ),
        "shard_core_management": t.HttpRouter(
            rule="PathPrefix(`/core/management`)",
            entryPoints=[http_entrypoint],
            service="shard_core",
            middlewares=["strip", "auth-management"],
            tls=make_http_cert_resolver(portal),
        ),
        "web-terminal": t.HttpRouter(
            rule="PathPrefix(`/`)",
            priority=1,
            entryPoints=[http_entrypoint],
            service="sundial" if settings().sundial.enabled else "web-terminal",
            tls=make_http_cert_resolver(portal),
        ),
        "traefik": t.HttpRouter(
            rule=f"HostRegexp(`traefik.{portal.domain}`)",
            entryPoints=[http_entrypoint],
            service="api@internal",
            middlewares=["auth-private"],
            tls=make_http_cert_resolver(portal),
        ),
    }

    _middlewares = {
        "strip": t.HttpMiddleware(
            root=t.HttpMiddlewareItem21(
                stripPrefix=t.StripPrefixMiddleware(prefixes=["/core/"])
            )
        ),
        "auth-private": t.HttpMiddleware(
            root=t.HttpMiddlewareItem9(
                forwardAuth=t.ForwardAuthMiddleware(
                    address="http://shard_core/internal/authenticate_terminal",
                    authResponseHeaders=[
                        "X-Ptl-Client-Type",
                        "X-Ptl-Client-Id",
                        "X-Ptl-Client-Name",
                    ],
                )
            )
        ),
        "auth-management": t.HttpMiddleware(
            root=t.HttpMiddlewareItem9(
                forwardAuth=t.ForwardAuthMiddleware(
                    address="http://shard_core/internal/authenticate_management"
                )
            )
        ),
        "auth-public": t.HttpMiddleware(
            root=t.HttpMiddlewareItem10(
                headers=t.HeadersMiddleware(
                    customRequestHeaders={
                        "X-Ptl-Client-Type": "public",
                        "X-Ptl-Client-Id": "",
                        "X-Ptl-Client-Name": "",
                    }
                )
            )
        ),
        "auth": t.HttpMiddleware(
            root=t.HttpMiddlewareItem9(
                forwardAuth=t.ForwardAuthMiddleware(
                    address="http://shard_core/internal/auth",
                    authResponseHeaders=["Cookie"],
                    authResponseHeadersRegex="^X-Ptl-.*",
                )
            )
        ),
        "app-error": t.HttpMiddleware(
            root=t.HttpMiddlewareItem8(
                errors=t.ErrorsMiddleware(
                    status=["500-599", "401"],
                    service="shard_core",
                    query="/internal/app_error/{status}",
                )
            )
        ),
    }
    _services = {
        "shard_core": t.HttpService(
            root=t.HttpServiceItem(
                loadBalancer=t.HttpLoadBalancerService(
                    servers=[t.Server(url="http://shard_core:80/")]
                )
            )
        ),
        "web-terminal": t.HttpService(
            root=t.HttpServiceItem(
                loadBalancer=t.HttpLoadBalancerService(
                    servers=[t.Server(url="http://web-terminal:80/")]
                )
            )
        ),
        "sundial": t.HttpService(
            root=t.HttpServiceItem(
                loadBalancer=t.HttpLoadBalancerService(
                    servers=[t.Server(url="http://sundial:80/")]
                )
            )
        ),
    }
    model.http = t.Http(routers=_routers, middlewares=_middlewares, services=_services)


MQTT_TLS_OPTIONS = "mqtt-only"


def _add_tcp_section(model: t.Model, portal: SafeIdentity):
    model.tcp = t.Tcp(
        routers={},
        services={},
    )
    if not _disable_ssl():
        # The MQTT router has no forwardAuth, and browsers send the shard's cookies
        # to every port, so it must refuse browsers: they always offer h2 or
        # http/1.1, which a server limited to "mqtt" rejects at the handshake.
        # Clients that offer no application protocol still connect.
        model.tls = t.Tls(options={MQTT_TLS_OPTIONS: t.Options(alpnProtocols=["mqtt"])})


def _add_router(
    model: t.Model, entrypoint: Entrypoint, app: InstalledApp, portal: SafeIdentity
):
    ep_value = entrypoint.entrypoint_port.value
    if entrypoint.entrypoint_port == EntrypointPort.HTTPS_443:
        http_entrypoint = "http" if _disable_ssl() else "https"
        name = f"{app.name}_{ep_value}"
        host_rule = f"Host(`{app.name}.{portal.domain}`)"
        # Both routers match the same host, so the explicit priority is what
        # makes the choice deterministic: the html router must outrank the
        # catch-all so a browser navigation (which matches both) takes it.
        model.http.routers[f"{name}_html"] = t.HttpRouter(
            rule=f"{host_rule} && HeadersRegexp(`Accept`, `text/html`)",
            priority=100,
            entryPoints=[http_entrypoint],
            service=name,
            middlewares=["app-error", "auth"],
            tls=make_http_cert_resolver(portal),
        )
        model.http.routers[name] = t.HttpRouter(
            rule=host_rule,
            priority=50,
            entryPoints=[http_entrypoint],
            service=name,
            middlewares=["auth"],
            tls=make_http_cert_resolver(portal),
        )
    elif entrypoint.entrypoint_port == EntrypointPort.MQTTS_1883:
        model.tcp.routers[f"{app.name}_{ep_value}"] = t.TcpRouter(
            rule=f"HostSNI(`{app.name}.{portal.domain}`)",
            entryPoints=["mqtt"],
            service=f"{app.name}_{ep_value}",
            tls=make_tcp_cert_resolver(portal),
        )
    else:
        raise ValueError("Invalid entrypoint")


def _add_service(model: t.Model, entrypoint: Entrypoint, app: InstalledApp):
    ep_value = entrypoint.entrypoint_port.value
    if entrypoint.entrypoint_port == EntrypointPort.HTTPS_443:
        model.http.services[f"{app.name}_{ep_value}"] = t.HttpService(
            root=t.HttpServiceItem(
                loadBalancer=t.HttpLoadBalancerService(
                    servers=[
                        t.Server(
                            url=f"http://{entrypoint.container_name}:{entrypoint.container_port}"
                        )
                    ]
                )
            )
        )
    elif entrypoint.entrypoint_port == EntrypointPort.MQTTS_1883:
        model.tcp.services[f"{app.name}_{ep_value}"] = t.TcpService(
            root=t.TcpServiceItem(
                loadBalancer=t.TcpLoadBalancerService(
                    servers=[
                        t.Server1(
                            address=f"{entrypoint.container_name}:{entrypoint.container_port}"
                        )
                    ]
                )
            )
        )
    else:
        raise ValueError("Invalid entrypoint")


def make_http_cert_resolver(portal: SafeIdentity):
    if _disable_ssl():
        return None
    return t.Tls1(
        certResolver="letsencrypt",
        domains=[t.Domain(main=portal.domain, sans=[f"*.{portal.domain}"])],
    )


def make_tcp_cert_resolver(portal: SafeIdentity):
    if _disable_ssl():
        return None
    return t.Tls3(
        certResolver="letsencrypt",
        domains=[t.Domain1(main=portal.domain, sans=[f"*.{portal.domain}"])],
        options=MQTT_TLS_OPTIONS,
    )


def _disable_ssl() -> bool:
    return settings().traefik.disable_ssl
