# Terraform Guardrails

Enforces Terraform-specific configuration best practices.

## Overview

This policy enforces Terraform-specific standards that don't transfer to other IaC frameworks: provider version pinning, module version pinning, and remote backend usage. It also bundles a set of AWS resource security checks relevant to SOC 2 — such as encryption at rest, logging, public-access blocking, and network ingress limits — each individually includable. All checks read from `.iac.native.terraform.files[]` and analyze the parsed HCL. For generic IaC checks (validity, WAF, datastores), see the `iac` policy.

## Policies

This policy provides the following guardrails (use `include` to select a subset):

| Policy | Description | Failure Meaning |
|--------|-------------|-----------------|
| `provider-versions-pinned` | Providers specify version constraints | Provider in `required_providers` has no `version` field |
| `module-versions-pinned` | Modules use pinned versions | Module missing `version` or `?ref=` in source |
| `remote-backend` | Remote backend configured | No `terraform { backend {} }` block found |
| `opentofu-state-encryption` | OpenTofu state encryption configured and enforced | No `terraform { encryption {} }` block, or `state.enforced` is not `true` |
| `min-provider-versions` | Providers meet minimum version requirements | Provider version constraint below required minimum |
| `allowed-resource-types` | Only allowed resource types are declared | A `resource` whose type matches nothing in `allowed_resource_types` (skipped until set) |

The checks below are AWS resource security guardrails relevant to SOC 2 (tagged with the `soc2` keyword). Each is individually includable — a future SOC 2 starter-pack can bundle them all:

| Policy | Description | Failure Meaning |
|--------|-------------|-----------------|
| `aws-alb-waf-enabled` | Public ALBs have a WAF web ACL associated | Internet-facing `aws_lb` with no `aws_wafv2_web_acl_association` |
| `aws-cloudtrail-multi-region` | CloudTrail is multi-region and ships to CloudWatch | No multi-region `aws_cloudtrail`, or no CloudWatch Logs group |
| `aws-security-group-no-public-postgres` | No public ingress to PostgreSQL | A security group allows `0.0.0.0/0` to port 5432 |
| `aws-security-group-no-public-ssh` | No public ingress to SSH | A security group allows `0.0.0.0/0` to port 22 |
| `aws-eks-control-plane-logging` | EKS control-plane logging enabled | `aws_eks_cluster` missing required `enabled_cluster_log_types` |
| `aws-elb-access-logging` | Load balancers log access requests | `aws_lb` / `aws_elb` without access logging enabled |
| `aws-ebs-snapshot-encryption` | EBS snapshots encrypted at rest | `aws_ebs_snapshot` without `encrypted = true` |
| `aws-ebs-volume-encryption` | EBS volumes encrypted at rest | `aws_ebs_volume` or block device without `encrypted = true` |
| `aws-elb-https-only` | Load balancers enforce HTTPS/TLS | Plaintext HTTP listener without an HTTPS redirect |
| `aws-guardduty-enabled` | GuardDuty detector enabled | No `aws_guardduty_detector` with `enable = true` |
| `aws-rds-cloudwatch-logging` | RDS exports logs to CloudWatch | RDS instance/cluster without `enabled_cloudwatch_logs_exports` |
| `aws-s3-block-public-access` | S3 buckets block public access | Bucket without a full `aws_s3_bucket_public_access_block` |
| `aws-s3-access-logging` | S3 buckets log access requests | Bucket without server access logging configured |
| `aws-tls-policy-approved` | TLS uses an approved policy | Listener `ssl_policy`, CloudFront `minimum_protocol_version` or API Gateway `security_policy` outside `approved_tls_policies` |
| `aws-stateful-backup-configured` | Stateful resources declare a backup | RDS with no/zero `backup_retention_period`, DynamoDB without PITR, EFS without an enabled `backup_policy` |
| `aws-vpc-flow-logs` | VPCs have flow logs enabled | `aws_vpc` without a matching `aws_flow_log` |
| `aws-security-group-no-public-admin-ports` | No public ingress to sensitive admin/database ports | A security group allows `0.0.0.0/0` to a port like RDP, MySQL, MSSQL, or Telnet |
| `aws-rds-encryption-at-rest` | RDS storage is encrypted at rest | `aws_db_instance` / `aws_rds_cluster` without `storage_encrypted = true` |
| `aws-rds-not-publicly-accessible` | RDS is not publicly accessible | An RDS instance sets `publicly_accessible = true` |
| `aws-rds-snapshot-encryption` | RDS snapshots encrypted at rest | Snapshot whose source DB is not `storage_encrypted` |
| `aws-s3-encryption-at-rest` | S3 buckets declare encryption at rest | Bucket without a server-side encryption configuration |
| `aws-s3-no-static-website` | S3 buckets do not host static websites | Bucket with a website configuration (public hosting) |
| `aws-s3-no-public-acl` | S3 buckets do not grant public ACL access | Bucket with a `public-read`/`public-read-write` ACL or AllUsers grant |
| `aws-iam-password-min-length` | IAM password policy enforces a minimum length | No `aws_iam_account_password_policy`, or length below the minimum |
| `aws-iam-no-direct-user-policies` | No IAM policies attached directly to users | Inline/managed policy attached to a user instead of a group or role |
| `aws-iam-role-permissions-boundary` | IAM roles set a permissions boundary | `aws_iam_role` without a non-empty `permissions_boundary` |
| `aws-imdsv2-required` | EC2 metadata requires IMDSv2, no extra hops | `aws_instance`/`aws_launch_template` without `http_tokens = "required"`, or with an explicit `http_put_response_hop_limit` above 1 |
| `aws-acm-cert-dns-validation` | ACM certificates use DNS validation | `aws_acm_certificate` using EMAIL (or unset) validation |
| `aws-eks-private-endpoint` | EKS clusters enable private endpoint access | Cluster without `endpoint_private_access` / `cluster_endpoint_private_access` |
| `aws-dynamodb-encryption` | DynamoDB tables declare encryption at rest | Table without a `server_side_encryption { enabled = true }` block |
| `aws-lambda-not-public` | Lambda functions are not publicly invokable | `principal = "*"` permission without source scope, or function URL with `authorization_type = NONE` |
| `aws-cloudtrail-log-file-validation` | CloudTrail validates log-file integrity | Trail without `enable_log_file_validation = true` |
| `aws-cloudtrail-kms-encryption` | CloudTrail logs encrypted with KMS | Trail without `kms_key_id` |
| `aws-s3-versioning-enabled` | S3 buckets have versioning enabled | Bucket with no `aws_s3_bucket_versioning` set to `Enabled` (or inline `versioning`, or Object Lock) |
| `aws-s3-deny-insecure-transport` | S3 bucket policies deny non-TLS requests | Bucket policy missing a Deny of `s3:*` to `"*"` when `aws:SecureTransport` is `false` |
| `aws-s3-abort-incomplete-multipart` | S3 buckets abort incomplete multipart uploads | No enabled, bucket-wide lifecycle rule with `abort_incomplete_multipart_upload` |
| `aws-s3-object-lock-enabled` | Designated S3 buckets have Object Lock enabled | A bucket matching `object_lock_buckets` without Object Lock (skipped until set) |
| `aws-dynamodb-deletion-protection` | DynamoDB tables have deletion protection | Table or replica without `deletion_protection_enabled = true` |
| `aws-secretsmanager-rotation-enabled` | Secrets Manager secrets have rotation configured | Secret with no `aws_secretsmanager_secret_rotation` carrying `rotation_rules` |
| `aws-secretsmanager-block-public-policy` | Secrets Manager resource policies block public access | Secret policy without `block_public_policy = true`, or an inline `policy` on the secret |
| `aws-iam-no-wildcard-actions` | IAM policies grant no wildcard actions | Allow of `*` or `service:*`, or Allow with `NotAction` |
| `aws-iam-passrole-scoped` | `iam:PassRole` is scoped to specific roles | `iam:PassRole` allowed on `*`, on every role (`role/*`), or through `NotResource` |

### How the AWS checks read Terraform

- Split S3 resources (`aws_s3_bucket_versioning`, `aws_s3_bucket_policy`, …) and the legacy inline blocks on `aws_s3_bucket` both count. They are matched to their bucket by reference, by bucket name, or through `for_each` over the bucket resource, within the same directory (Terraform module) only.
- Policy documents are read from heredoc JSON, `jsonencode()`, `aws_iam_policy_document` data sources (including `source_policy_documents` / `override_policy_documents`) and locals.
- Anything Terraform has to evaluate (`file()`, variables, functions such as `concat()`, `dynamic` blocks) can't be checked statically. The checks that forbid something (the IAM checks) don't fail on it; the checks that require something fail and say why.
- IAM checks cover permission policies (`aws_iam_policy`, role/user/group policies, `inline_policy`). Trust policies, and `aws_iam_policy` resources used as a permissions boundary, are not grants and are skipped. So are attached AWS-managed policies, whose documents aren't in the repository.
- `allowed-resource-types` checks `resource` blocks only. Resources created inside a module that comes from outside the repository aren't visible to it.

## Required Data

This policy reads from the following Component JSON paths:

| Path | Type | Provided By |
|------|------|-------------|
| `.iac.native.terraform.files[]` | array | `terraform` collector |

**Note:** Ensure the `terraform` collector is configured before enabling this policy.

## Installation

Add to your `lunar-config.yml`:

```yaml
collectors:
  - uses: github://earthly/lunar-lib/collectors/terraform@main
    on: [infra]

policies:
  - uses: github://earthly/lunar-lib/policies/terraform@main
    on: [infra]
    enforcement: report-pr
    # include: [provider-versions-pinned, remote-backend]  # Only run specific checks
    # with:
    #   required_backend_types: "s3,gcs,remote"  # Restrict allowed backend types
    #   min_provider_versions: '{"aws": "5.0", "random": "3.0"}'  # Enforce minimum versions
    #   allowed_resource_types: |
    #     aws_s3_*            # S3 buckets and their split configuration resources
    #     aws_dynamodb_table
    #   object_lock_buckets: |
    #     *audit*             # glob on the resource name, bucket or bucket_prefix
```

## Examples

### Passing Example

A component with pinned providers, versioned modules, and a remote backend:

```json
{
  "iac": {
    "native": {
      "terraform": {
        "files": [
          {
            "path": "main.tf",
            "hcl": {
              "terraform": [
                {
                  "required_providers": [
                    {
                      "aws": {"source": "hashicorp/aws", "version": "~> 5.0"},
                      "random": {"source": "hashicorp/random", "version": ">= 3.0"}
                    }
                  ],
                  "backend": [
                    {"s3": {"bucket": "my-state", "key": "state.tfstate"}}
                  ]
                }
              ],
              "module": {
                "vpc": [{"source": "terraform-aws-modules/vpc/aws", "version": "5.1.0"}]
              }
            }
          }
        ]
      }
    }
  }
}
```

### Failing Example

A component with unpinned providers, unversioned modules, and no backend:

```json
{
  "iac": {
    "native": {
      "terraform": {
        "files": [
          {
            "path": "main.tf",
            "hcl": {
              "terraform": [
                {
                  "required_providers": [
                    {
                      "aws": {"source": "hashicorp/aws"},
                      "random": {"source": "hashicorp/random"}
                    }
                  ]
                }
              ],
              "module": {
                "vpc": [{"source": "terraform-aws-modules/vpc/aws"}],
                "rds": [{"source": "git::https://github.com/org/tf-module.git"}]
              }
            }
          }
        ]
      }
    }
  }
}
```

**Failure messages:**
- `Providers without version constraints: aws, random. Add version constraints in required_providers to ensure reproducible deployments.`
- `Modules without pinned versions: vpc, rds. Add version constraints or use ?ref= to pin module sources.`
- `No backend configured. Terraform state is stored locally, which is fragile and cannot be shared across teams.`

## Remediation

When this policy fails, resolve it by:

1. **For `provider-versions-pinned` failures:** Add `version` constraints to each provider in `required_providers`:
   ```hcl
   terraform {
     required_providers {
       aws = {
         source  = "hashicorp/aws"
         version = "~> 5.0"
       }
     }
   }
   ```
2. **For `module-versions-pinned` failures:** Add `version` to registry modules or `?ref=` to git sources:
   ```hcl
   module "vpc" {
     source  = "terraform-aws-modules/vpc/aws"
     version = "5.1.0"
   }
   ```
3. **For `remote-backend` failures:** Configure a remote backend for shared state:
   ```hcl
   terraform {
     backend "s3" {
       bucket = "my-terraform-state"
       key    = "state.tfstate"
       region = "us-east-1"
     }
   }
   ```
