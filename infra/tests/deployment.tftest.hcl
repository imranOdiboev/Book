# Local contract checks. The Yandex provider is always mocked.
mock_provider "yandex" {}

variables {
  cloud_id     = "examplecloud"
  folder_id    = "examplefolder"
  app_commit   = "0123456789abcdef0123456789abcdef01234567"
  allowed_cidr = "203.0.113.4/32"
}

run "demo" {
  command = plan
  assert {
    condition = length(yandex_compute_instance.app) == 2 && alltrue([
      for vm in yandex_compute_instance.app : !vm.network_interface[0].nat
    ])
    error_message = "Обе ВМ должны оставаться без публичных IP."
  }

  assert {
    condition = (
      length(yandex_alb_target_group.app.target) == 2 &&
      yandex_alb_backend_group.app.http_backend[0].healthcheck[0].http_healthcheck[0].path == "/healthz" &&
      length(yandex_alb_load_balancer.app.listener[0].http) == 1
    )
    error_message = "Ожидаются две цели, HTTP и проверка /healthz."
  }

  assert {
    condition = (
      !one(yandex_storage_bucket.covers.anonymous_access_flags).read &&
      !one(yandex_storage_bucket.covers.anonymous_access_flags).list &&
      !yandex_storage_bucket.covers.force_destroy &&
      !one(yandex_mdb_postgresql_cluster.main.host).assign_public_ip
    )
    error_message = "База и бакет должны оставаться приватными, обложки должны быть защищены от terraform destroy."
  }
}

run "https" {
  command = plan
  variables {
    registry_image = "cr.yandex/testregistry/bookshelf@sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
    tls = {
      domain         = "books.example.org"
      certificate_id = "testcertificate"
    }
  }

  assert {
    condition = (
      length(yandex_resourcemanager_folder_iam_member.pull) == 1 &&
      length(yandex_alb_load_balancer.app.listener[0].tls) == 1 &&
      length(yandex_alb_load_balancer.app.listener[0].http) == 0 &&
      output.site_url == "https://books.example.org"
    )
    error_message = "При наличии сертификата балансировщик должен принимать только HTTPS."
  }
}
