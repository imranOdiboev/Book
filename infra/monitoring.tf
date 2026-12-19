resource "yandex_resourcemanager_folder_iam_member" "metrics" {
  folder_id = var.folder_id
  member    = "serviceAccount:${yandex_iam_service_account.app.id}"
  role      = "monitoring.editor"
}

locals {
  ready_query = "{service=\"custom\", name=\"bookshelf.ready\", project=\"${local.name}\", node=\"*\"}"
  charts = [
    {
      title   = "Готовность Flask и PostgreSQL по ВМ (1 — доступно, 0 — ошибка)"
      queries = [local.ready_query]
    },
    {
      title   = "Запросы к балансировщику по HTTP-кодам, запросов/с"
      queries = ["{service=\"application-load-balancer\", name=\"load_balancer.requests_count_per_second\", load_balancer=\"${yandex_alb_load_balancer.app.name}\", code=\"*\"}"]
    },
    {
      title   = "Загрузка CPU, %"
      queries = [for vm in yandex_compute_instance.app : "{service=\"compute\", name=\"cpu_usage\", resource_id=\"${vm.id}\"}"]
    },
    {
      title   = "Входящий трафик виртуальных машин, байт"
      queries = [for vm in yandex_compute_instance.app : "{service=\"compute\", name=\"network_received_bytes\", resource_id=\"${vm.id}\"}"]
    },
  ]
}

resource "yandex_monitoring_dashboard" "main" {
  name  = local.name
  title = "BookShelf — ${local.name}"
  dynamic "widgets" {
    for_each = local.charts
    content {
      chart {
        title          = widgets.value.title
        display_legend = true
        queries {
          dynamic "target" {
            for_each = widgets.value.queries
            content {
              query     = target.value
              text_mode = true
            }
          }
        }
        visualization_settings {
          type = "VISUALIZATION_TYPE_LINE"
        }
      }
      position {
        x = (widgets.key % 2) * 18
        y = floor(widgets.key / 2) * 10
        w = 18
        h = 10
      }
    }
  }
}
