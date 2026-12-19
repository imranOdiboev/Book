resource "yandex_mdb_postgresql_cluster" "main" {
  name               = "${local.name}-postgres"
  environment        = "PRESTABLE"
  network_id         = yandex_vpc_network.main.id
  security_group_ids = [yandex_vpc_security_group.db.id]

  config {
    version = "16"
    resources {
      resource_preset_id = "s3-c2-m8"
      disk_type_id       = "network-ssd"
      disk_size          = 20
    }
    pooler_config {
      pooling_mode = "SESSION"
    }
  }

  host {
    zone             = local.zones.a
    subnet_id        = yandex_vpc_subnet.app["a"].id
    assign_public_ip = false
  }
}

resource "random_password" "db" {
  length      = 32
  special     = false
  min_lower   = 1
  min_upper   = 1
  min_numeric = 1
}

resource "yandex_mdb_postgresql_user" "app" {
  cluster_id = yandex_mdb_postgresql_cluster.main.id
  name       = "bookshelf"
  password   = random_password.db.result
}

resource "yandex_mdb_postgresql_database" "app" {
  cluster_id = yandex_mdb_postgresql_cluster.main.id
  name       = "bookshelf"
  owner      = yandex_mdb_postgresql_user.app.name
}
