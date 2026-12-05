# Estado remoto: el bucket se crea fuera de Terraform (antes del primer deploy).
terraform {
  backend "gcs" {
    bucket = "t-mobile-geap-sbox-tfstate"
    prefix = "terraform/state"
  }
}
