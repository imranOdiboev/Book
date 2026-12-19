resource "yandex_alb_target_group" "app" {
  name = "${local.name}-targets"

  dynamic "target" {
    for_each = yandex_compute_instance.app
    content {
      subnet_id  = target.value.network_interface[0].subnet_id
      ip_address = target.value.network_interface[0].ip_address
    }
  }
}

resource "yandex_alb_backend_group" "app" {
  name = "${local.name}-backends"
  http_backend {
    name             = "flask"
    port             = 8000
    weight           = 1
    target_group_ids = [yandex_alb_target_group.app.id]

    healthcheck {
      interval            = "10s"
      timeout             = "4s"
      healthy_threshold   = 2
      unhealthy_threshold = 2
      http_healthcheck {
        path = "/healthz"
      }
    }
  }
}

resource "yandex_alb_http_router" "app" {
  name = "${local.name}-router"
}

resource "yandex_alb_virtual_host" "app" {
  name           = "${local.name}-site"
  http_router_id = yandex_alb_http_router.app.id
  authority      = var.tls == null ? ["*"] : [var.tls.domain]

  route {
    name = "all"
    http_route {
      http_route_action {
        backend_group_id = yandex_alb_backend_group.app.id
        timeout          = "30s"
      }
    }
  }
}

resource "yandex_alb_load_balancer" "app" {
  name               = "${local.name}-alb"
  network_id         = yandex_vpc_network.main.id
  security_group_ids = [yandex_vpc_security_group.alb.id]

  allocation_policy {
    dynamic "location" {
      for_each = local.zones
      content {
        zone_id   = location.value
        subnet_id = yandex_vpc_subnet.alb[location.key].id
      }
    }
  }

  listener {
    name = "web"
    endpoint {
      ports = [local.port]
      address {
        external_ipv4_address {}
      }
    }

    dynamic "http" {
      for_each = var.tls == null ? [1] : []
      content {
        handler {
          http_router_id = yandex_alb_http_router.app.id
        }
      }
    }
    dynamic "tls" {
      for_each = var.tls[*]
      content {
        default_handler {
          certificate_ids = [tls.value.certificate_id]
          http_handler {
            http_router_id = yandex_alb_http_router.app.id
          }
        }
      }
    }
  }

  depends_on = [yandex_alb_virtual_host.app]
}
