<!-- START doctoc generated TOC please keep comment here to allow auto update -->
<!-- DON'T EDIT THIS SECTION, INSTEAD RE-RUN doctoc TO UPDATE -->
**Table of Contents** *generated with [DocToc](https://github.com/thlorenz/doctoc)*

- [ADR-d5e6: Cloud provider selection: Google Cloud, with Cloud Run](#adr-d5e6-cloud-provider-selection-google-cloud-with-cloud-run)
  - [Context](#context)
  - [Decision](#decision)
  - [Alternatives rejected](#alternatives-rejected)
  - [Comparison with AWS and Azure, written after the decision](#comparison-with-aws-and-azure-written-after-the-decision)
    - [Free tiers and limits](#free-tiers-and-limits)
    - [Pros and cons](#pros-and-cons)
    - [Result](#result)
  - [Consequences](#consequences)

<!-- END doctoc generated TOC please keep comment here to allow auto update -->

# ADR-d5e6: Cloud provider selection: Google Cloud, with Cloud Run

- Status: accepted. The "one service" count is superseded by [ADR-8a8a](ADR-8a8a-two-backends-typescript-leads.md): two services.
- Date: 2026-11-05
- Amended 2026-12-23 ([CHB-275](https://islomar.atlassian.net/browse/CHB-275)): new title, the cost reason, and a comparison with AWS and Azure. The decision does not change.

## Context

The app must run in the cloud, dockerized, at the lowest cost, and run the same way locally.

The question on 2026-11-05 was which hosting option is the cheapest, not which cloud provider is the best.
AWS and Azure were not evaluated.

## Decision

- Google Cloud Run, one service, `max-instances=1`, scale to zero.
  The reason is cost: its free tier covers the traffic of a kata, and it runs the same container image as `docker compose`.
- GitHub Actions deploys from `main` with Workload Identity Federation. No service account keys.
- The deploy service account gets only what deploying needs. A separate runtime service account runs the app.
- A budget alert on the project. It warns, it does not stop spending.

## Alternatives rejected

- Fly.io: no free plan for new accounts.
- Render free tier: sleeps after 15 minutes, free Postgres expires.
- A VPS: free or cheap, but the server must be patched by hand.

## Comparison with AWS and Azure, written after the decision

This section dates from 2026-12-23. It did not influence the decision.
Prices are in US dollars, from the providers' pages on that date. Monthly costs are calculated with 730 hours.

### Free tiers and limits

| | Google Cloud Run | Azure Container Apps (Consumption) | AWS Lambda | AWS ECS on Fargate |
| --- | --- | --- | --- | --- |
| Free compute per month | [180,000 vCPU-seconds and 360,000 GiB-seconds](https://cloud.google.com/run/pricing) | [180,000 vCPU-seconds and 360,000 GiB-seconds](https://azure.microsoft.com/en-us/pricing/details/container-apps/) | [400,000 GB-seconds](https://aws.amazon.com/lambda/pricing/) | None listed on the [pricing page](https://aws.amazon.com/fargate/pricing/) |
| Free requests per month | 2 million | 2 million | 1 million | Not applicable |
| Free allowance is shared by | The billing account | The subscription | Not checked | Not applicable |
| Cost while idle | [None](https://cloud.google.com/run/pricing) | [None at zero replicas](https://learn.microsoft.com/en-us/azure/container-apps/scale-app) | None: billed per request and duration | About $9 for a 0.25 vCPU, 0.5 GB task that runs all month (us-east-1) |
| Private image storage | [0.5 GB free](https://cloud.google.com/artifact-registry/pricing), then about $0.10 per GB | No free tier listed. Basic is [$0.1666 a day](https://prices.azure.com/api/retail/prices?$filter=serviceName%20eq%20%27Container%20Registry%27%20and%20armRegionName%20eq%20%27westeurope%27%20and%20skuName%20eq%20%27Basic%27), about $5 a month | [500 MB free for one year](https://aws.amazon.com/ecr/pricing/), then $0.10 per GB | Same as Lambda |
| Credit for a new account | [$300 for 90 days](https://docs.cloud.google.com/free/docs/free-cloud-features) | [$200 for 30 days](https://azure.microsoft.com/en-us/pricing/free-services/) | [$100, up to $200](https://aws.amazon.com/free/) | Same as Lambda |

The free compute of Cloud Run is 50 hours a month of one active instance with 1 vCPU. Both services of this app share it.

AWS App Runner was the closest AWS match to Cloud Run. It is [closed to new customers](https://docs.aws.amazon.com/apprunner/latest/dg/apprunner-availability-change.html).

### Pros and cons

Google Cloud:

- Pro: the image runs unchanged, and one instance serves [many requests at once](https://docs.cloud.google.com/run/docs/about-concurrency). With `max-instances=1` they share the in-memory data.
- Pro: the Free Tier has [no end date](https://docs.cloud.google.com/free/docs/free-cloud-features). Google can change it with 30 days' notice.
- Con: outbound traffic from `europe-west1` has [no free allowance](https://cloud.google.com/run/pricing).
- Con: `max-instances` can be [exceeded for a short time](https://docs.cloud.google.com/run/docs/configuring/max-instances), so two instances can hold different data.
- Con: a budget alert [does not cap spending](https://docs.cloud.google.com/billing/docs/how-to/budgets).

Azure:

- Pro: Container Apps has the same free compute and requests as Cloud Run, scales to zero, and accepts a maximum of [one replica](https://learn.microsoft.com/en-us/azure/container-apps/scale-app).
- Pro: GitHub Actions can log in [without stored keys](https://learn.microsoft.com/en-us/azure/developer/github/connect-from-azure-openid-connect).
- Con: its own registry costs about $5 a month. An [external registry](https://learn.microsoft.com/en-us/azure/container-apps/containers) avoids that cost, but adds a vendor.
- Con: CPU and memory come in [fixed pairs](https://learn.microsoft.com/en-us/azure/container-apps/containers). 1 vCPU needs 2 GiB; this app uses 512 MiB.
- Con: the App Service free plan is limited to [60 CPU minutes a day](https://azure.microsoft.com/en-us/pricing/details/app-service/linux/) and is not supported for production.

AWS:

- Pro: Lambda has a free tier for compute, and GitHub Actions can log in [without stored keys](https://docs.aws.amazon.com/IAM/latest/UserGuide/id_roles_create_for-idp_oidc.html).
- Con: a Lambda image must implement the [Lambda runtime API](https://docs.aws.amazon.com/lambda/latest/dg/images-create.html). The current image is a plain web server and needs an adapter.
- Con: Lambda starts [a separate instance for each concurrent request](https://docs.aws.amazon.com/lambda/latest/dg/lambda-concurrency.html). In-memory data would differ between them.
- Con: Fargate has no free compute. A load balancer adds about $16 a month ([$0.0225 an hour](https://aws.amazon.com/elasticloadbalancing/pricing/), us-east-1).
- Con: on the free plan, the account [closes after six months](https://docs.aws.amazon.com/awsaccountbilling/latest/aboutv2/free-tier-plans.html) or when the credit is used up, unless it is upgraded.

### Result

- AWS fits this app worse: Lambda needs changes to the image and breaks the in-memory data, and Fargate costs money while idle.
- Azure Container Apps fits about as well as Cloud Run. Free compute does not separate them. The registry cost and the memory pairs favour Google Cloud by a small margin.
- Moving now has a cost: deploys, Terraform, telemetry and the planned login ([ADR-50e4](ADR-50e4-authentication-with-identity-platform.md)) are built on Google Cloud.
- Compare again if Google changes the free tier, or when the app gets a database.

## Consequences

- The kata uses in-memory repositories. Data is lost when the instance scales to zero or restarts.
  `max-instances=1` keeps one consistent view of the data. Persistence is a later ticket.
