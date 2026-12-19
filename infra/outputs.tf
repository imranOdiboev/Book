output "alb_ipv4" {
  value = yandex_alb_load_balancer.app.listener[0].endpoint[0].address[0].external_ipv4_address[0].address
}

output "site_url" {
  value = var.tls == null ? "http://${yandex_alb_load_balancer.app.listener[0].endpoint[0].address[0].external_ipv4_address[0].address}" : "https://${var.tls.domain}"
}

output "admin_password" {
  value     = random_password.admin.result
  sensitive = true
}

output "nodes" {
  value = { for vm in yandex_compute_instance.app : vm.name => vm.id }
}

output "dashboard_id" {
  value = yandex_monitoring_dashboard.main.id
}

output "alert_query" {
  value = local.ready_query
}

output "covers_bucket" {
  value = yandex_storage_bucket.covers.bucket
}

output "function_id" {
  value = yandex_function.event.id
}
