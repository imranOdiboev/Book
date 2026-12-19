resource "yandex_vpc_network" "main" {
  name = local.name
}

resource "yandex_vpc_gateway" "nat" {
  name = "${local.name}-nat"
  shared_egress_gateway {}
}

resource "yandex_vpc_route_table" "private" {
  network_id = yandex_vpc_network.main.id
  name       = "${local.name}-private"
  static_route {
    destination_prefix = "0.0.0.0/0"
    gateway_id         = yandex_vpc_gateway.nat.id
  }
}

resource "yandex_vpc_subnet" "app" {
  for_each       = local.zones
  name           = "${local.name}-app-${each.key}"
  network_id     = yandex_vpc_network.main.id
  zone           = each.value
  v4_cidr_blocks = [each.key == "a" ? "10.40.1.0/24" : "10.40.2.0/24"]
  route_table_id = yandex_vpc_route_table.private.id
}

resource "yandex_vpc_subnet" "alb" {
  for_each       = local.zones
  name           = "${local.name}-alb-${each.key}"
  network_id     = yandex_vpc_network.main.id
  zone           = each.value
  v4_cidr_blocks = [each.key == "a" ? "10.40.11.0/24" : "10.40.12.0/24"]
}

resource "yandex_vpc_security_group" "alb" {
  name       = "${local.name}-alb"
  network_id = yandex_vpc_network.main.id

  ingress {
    protocol       = "TCP"
    port           = local.port
    v4_cidr_blocks = [var.allowed_cidr]
  }
  ingress {
    protocol          = "TCP"
    port              = 30080
    predefined_target = "loadbalancer_healthchecks"
  }
  egress {
    protocol       = "ANY"
    v4_cidr_blocks = ["0.0.0.0/0"]
  }
}

resource "yandex_vpc_security_group" "app" {
  name       = "${local.name}-app"
  network_id = yandex_vpc_network.main.id

  ingress {
    protocol          = "TCP"
    port              = 8000
    security_group_id = yandex_vpc_security_group.alb.id
  }
  egress {
    protocol       = "ANY"
    v4_cidr_blocks = ["0.0.0.0/0"]
  }
}

resource "yandex_vpc_security_group" "db" {
  name       = "${local.name}-db"
  network_id = yandex_vpc_network.main.id

  ingress {
    protocol          = "TCP"
    port              = 6432
    security_group_id = yandex_vpc_security_group.app.id
  }
  ingress {
    protocol          = "ANY"
    predefined_target = "self_security_group"
  }
  egress {
    protocol          = "ANY"
    predefined_target = "self_security_group"
  }
}
