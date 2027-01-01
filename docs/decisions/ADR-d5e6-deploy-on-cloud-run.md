<!-- START doctoc generated TOC please keep comment here to allow auto update -->
<!-- DON'T EDIT THIS SECTION, INSTEAD RE-RUN doctoc TO UPDATE -->
**Table of Contents** *generated with [DocToc](https://github.com/thlorenz/doctoc)*

- [ADR-d5e6: Cloud provider selection: Google Cloud, with Cloud Run](#adr-d5e6-cloud-provider-selection-google-cloud-with-cloud-run)
  - [Context](#context)
  - [Decision](#decision)
  - [Alternatives rejected](#alternatives-rejected)
  - [Comparison with AWS and Azure, written after the decision](#comparison-with-aws-and-azure-written-after-the-decision)
    - [Containers](#containers)
    - [Kubernetes](#kubernetes)
    - [Other services](#other-services)
    - [Monthly cost with PostgreSQL](#monthly-cost-with-postgresql)
    - [Pros and cons](#pros-and-cons)
    - [Result](#result)
  - [Database: Neon, Cloud SQL or Firestore](#database-neon-cloud-sql-or-firestore)
    - [Comparison](#comparison)
    - [Proposal](#proposal)
  - [Advice for a new side project with Kubernetes](#advice-for-a-new-side-project-with-kubernetes)
    - [When everything must be free](#when-everything-must-be-free)
  - [Consequences](#consequences)

<!-- END doctoc generated TOC please keep comment here to allow auto update -->

# ADR-d5e6: Cloud provider selection: Google Cloud, with Cloud Run

- Status: accepted. The "one service" count is superseded by [ADR-8a8a](ADR-8a8a-two-backends-typescript-leads.md): two services.
- Date: 2026-11-05
- Amended 2026-12-23 ([CHB-275](https://islomar.atlassian.net/browse/CHB-275)): new title, the cost reason, and a comparison with AWS and Azure. The decision does not change.
  It also adds a [database comparison](#database-neon-cloud-sql-or-firestore) with a proposal that is not accepted yet,
  and [advice for a new side project](#advice-for-a-new-side-project-with-kubernetes), which is not a decision about this app.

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

### Containers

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

### Kubernetes

Each provider also runs managed Kubernetes. The costs are for one small container that runs all month, without a load balancer or a database.

| | Google GKE Autopilot | AWS EKS | Azure AKS |
| --- | --- | --- | --- |
| Control plane | $0.10 an hour. A [monthly credit of $74.40](https://cloud.google.com/kubernetes-engine/pricing) covers one cluster | [$0.10 an hour](https://aws.amazon.com/eks/pricing/), about $73 a month. $0.60 on an old Kubernetes version | [Free tier](https://azure.microsoft.com/en-us/pricing/details/kubernetes-service/) without an SLA, or $0.10 an hour with one |
| Compute | Per pod: [$0.0445 per vCPU and $0.0049 per GiB](https://cloud.google.com/kubernetes-engine/pricing) an hour (Iowa) | Per node: `t4g.small` at [$0.0184 an hour](https://docs.aws.amazon.com/awsaccountbilling/latest/aboutv2/price-changes.html) (Ireland) | Per node: [at least 4 vCPUs](https://learn.microsoft.com/en-us/azure/aks/use-system-pools) for the system pool, from $0.148 an hour (West Europe) |
| Smallest cost per month | About $10 for a pod with 0.25 vCPU and 0.5 GiB | About $86 with one node | About $108 with one node |

- Kubernetes gives this app nothing it needs now. It has two stateless services, one instance each, and no team that runs a cluster.
- It costs more than Cloud Run, which is free at this traffic, and it adds work: manifests, cluster upgrades and network rules.
- Pro: the same manifests run on the three providers, so a later move is cheaper. The database, login and telemetry stay tied to the provider.
- Google is the cheapest of the three for Kubernetes. If the app needs it later, this decision still holds.
- The EKS and AKS node prices are for ARM machines. The image would need an ARM build. Azure asks for at least two nodes in a production system pool, which doubles its cost.
- The Azure price API lists a `FreeTierInfrastructureCost` of $0.05 an hour for AKS since 2026-10-01. The pricing page does not mention it. When it applies is not known.

### Other services

The app will need more than containers. "Free" means a monthly allowance with no end date on the page, unless the cell says otherwise.

| Need | Google Cloud | AWS | Azure |
| --- | --- | --- | --- |
| Smallest managed PostgreSQL | Cloud SQL `db-f1-micro`, [$0.0105 an hour](https://cloud.google.com/sql/pricing) (Iowa price, no SLA). No free tier, only a 30-day trial | RDS `db.t4g.micro`, [$0.017 an hour](https://aws.amazon.com/rds/postgresql/pricing/) (Ireland). [Free for up to 6 months](https://aws.amazon.com/rds/free/) on a new account | Flexible Server B1MS, [$0.0199 an hour](https://azure.microsoft.com/en-us/pricing/details/postgresql/flexible-server/) (West Europe). [Free for 12 months](https://azure.microsoft.com/en-us/pricing/purchase-options/azure-account) on a new account |
| PostgreSQL that costs nothing while idle | None found | [Aurora DSQL](https://aws.amazon.com/rds/aurora/dsql/pricing/): 100,000 units and 1 GiB free, [a subset of PostgreSQL](https://docs.aws.amazon.com/aurora-dsql/latest/userguide/working-with-postgresql-compatibility.html). [Aurora Serverless v2](https://docs.aws.amazon.com/AmazonRDS/latest/AuroraUserGuide/aurora-serverless-v2-auto-pause.html) pauses, storage is still charged | None found. [Azure SQL](https://learn.microsoft.com/en-us/azure/azure-sql/database/free-offer) has a free 32 GB database that pauses, but it is SQL Server |
| Document database | [Firestore](https://cloud.google.com/firestore/pricing): 1 GiB, 50,000 reads and 20,000 writes a day | [DynamoDB](https://aws.amazon.com/dynamodb/pricing/): 25 GB, 25 read and 25 write units | [Cosmos DB](https://learn.microsoft.com/en-us/azure/cosmos-db/free-tier): 25 GB, 1,000 request units a second |
| Login, free monthly users | [Identity Platform](https://cloud.google.com/identity-platform/pricing): 50,000 | [Cognito](https://aws.amazon.com/cognito/pricing/): 10,000 | [Entra External ID](https://azure.microsoft.com/en-us/pricing/details/microsoft-entra-external-id/): 50,000 |
| Logs, free per month | [50 GiB](https://cloud.google.com/stackdriver/pricing) | [5 GB](https://aws.amazon.com/cloudwatch/pricing/) | [5 GB](https://azure.microsoft.com/en-us/pricing/details/monitor/) |
| Secrets | [6 versions free](https://cloud.google.com/secret-manager/pricing) | [Parameter Store](https://aws.amazon.com/systems-manager/pricing/) is free. [Secrets Manager](https://aws.amazon.com/secrets-manager/pricing/) costs $0.40 per secret | [$0.03 per 10,000 operations](https://azure.microsoft.com/en-us/pricing/details/key-vault/) |
| Queue | [Pub/Sub](https://docs.cloud.google.com/free/docs/free-cloud-features): 10 GiB free | [SQS](https://aws.amazon.com/sqs/pricing/): 1 million requests free | Service Bus: $0.05 per million operations. No free amount found |
| Web firewall | [Cloud Armor](https://cloud.google.com/armor/pricing): about $6 for one policy and one rule, plus a load balancer | [CloudFront free plan](https://aws.amazon.com/cloudfront/pricing/) includes 5 firewall rules | Front Door has a base fee of $35. No free firewall found |
| Outbound traffic, free per month | [1 GiB](https://cloud.google.com/vpc/network-pricing) | [100 GB](https://aws.amazon.com/ec2/pricing/on-demand/) | [100 GB](https://azure.microsoft.com/en-us/pricing/details/bandwidth/) |

- Azure prices without a visible amount on their page come from the [Azure retail price API](https://learn.microsoft.com/en-us/rest/api/cost-management/retail-prices/azure-retail-prices).
  The RDS price comes from the [AWS price list](https://docs.aws.amazon.com/awsaccountbilling/latest/aboutv2/price-changes.html).
- File storage is not compared. Google's free 5 GB covers [US regions only](https://docs.cloud.google.com/free/docs/free-cloud-features). The AWS and Azure amounts were not found.
- PostgreSQL can also come from outside the cloud provider. [Neon](https://neon.com/pricing) has a permanent free plan with [1 GB per project](https://neon.com/docs/introduction/plans) that pauses when idle.
  It runs [on AWS](https://neon.com/docs/introduction/regions), so an app on Google Cloud reaches it over the internet, through a second vendor.

### Monthly cost with PostgreSQL

An estimate for this app at almost no traffic. The managed servers have 10 GB of storage on Google Cloud and 32 GB on Azure.
Image storage above the free amount costs about $0.10 per GB more on Google Cloud and AWS. On AWS the free amount ends after one year.
The Fargate rows leave out the public IPv4 address, which AWS [charges separately](https://aws.amazon.com/fargate/pricing/).
The regions differ, so the totals are not exact equivalents: Cloud SQL uses Iowa prices, Fargate and the load balancer us-east-1, Azure West Europe.

| Option | Cost per month |
| --- | --- |
| Cloud Run and Neon free | $0 |
| Cloud Run and Cloud SQL | About $9.40, from the first day |
| Azure Container Apps, its registry and PostgreSQL | About $5 (registry) in the first 12 months, then about $24 (registry, B1MS and 32 GB of storage) |
| Lambda and Aurora DSQL | About $0. The image needs an adapter, and the schema must fit DSQL |
| Fargate and Aurora DSQL | About $9, or $25 with a load balancer |

The budget alert is 5 EUR a month, so Cloud SQL would trigger it.

### Pros and cons

Google Cloud:

- Pro: the image runs unchanged, and one instance serves [many requests at once](https://docs.cloud.google.com/run/docs/about-concurrency). With `max-instances=1` they share the in-memory data.
- Pro: the Free Tier has [no end date](https://docs.cloud.google.com/free/docs/free-cloud-features). Google can change it with 30 days' notice.
- Pro: the largest free log allowance of the three, and more free logins than AWS.
- Con: the weakest free database offer. It has no free PostgreSQL and the smallest free document database.
- Con: almost no free outbound traffic: 1 GiB a month, against 100 GB on AWS and Azure.
- Con: `max-instances` can be [exceeded for a short time](https://docs.cloud.google.com/run/docs/configuring/max-instances), so two instances can hold different data.
- Con: a budget alert [does not cap spending](https://docs.cloud.google.com/billing/docs/how-to/budgets).

Azure:

- Pro: Container Apps has the same free compute and requests as Cloud Run, scales to zero, and accepts a maximum of [one replica](https://learn.microsoft.com/en-us/azure/container-apps/scale-app).
- Pro: GitHub Actions can log in [without stored keys](https://learn.microsoft.com/en-us/azure/developer/github/connect-from-azure-openid-connect).
- Pro: PostgreSQL is free for 12 months, and 50,000 logins and 100 GB of outbound traffic are free.
- Con: after 12 months, its PostgreSQL is the most expensive of the three.
- Con: its own registry costs about $5 a month. An [external registry](https://learn.microsoft.com/en-us/azure/container-apps/containers) avoids that cost, but adds a vendor.
- Con: CPU and memory come in [fixed pairs](https://learn.microsoft.com/en-us/azure/container-apps/containers). 1 vCPU needs 2 GiB; this app uses 512 MiB.
- Con: the App Service free plan is limited to [60 CPU minutes a day](https://azure.microsoft.com/en-us/pricing/details/app-service/linux/) and is not supported for production.

AWS:

- Pro: Lambda has a free tier for compute, and GitHub Actions can log in [without stored keys](https://docs.aws.amazon.com/IAM/latest/UserGuide/id_roles_create_for-idp_oidc.html).
- Pro: the best database offer of the three providers. Only AWS has a free database without an end date that is compatible with a subset of PostgreSQL.
  Aurora Serverless v2 also pauses when idle.
- Con: a Lambda image must implement the [Lambda runtime API](https://docs.aws.amazon.com/lambda/latest/dg/images-create.html). The current image is a plain web server and needs an adapter.
- Con: Lambda starts [a separate instance for each concurrent request](https://docs.aws.amazon.com/lambda/latest/dg/lambda-concurrency.html). In-memory data would differ between them. A database removes this problem for the data, not for the in-app rate limits.
- Con: Fargate has no free compute. A load balancer adds about $16 a month ([$0.0225 an hour](https://aws.amazon.com/elasticloadbalancing/pricing/), us-east-1).
- Con: on the free plan, the account [closes after six months](https://docs.aws.amazon.com/awsaccountbilling/latest/aboutv2/free-tier-plans.html) or when the credit is used up, unless it is upgraded.

### Result

No provider wins on every service.

- Google Cloud is the best fit for what runs today: containers, logs and the planned login ([ADR-50e4](ADR-50e4-authentication-with-identity-platform.md)).
- AWS is the best fit for a free database, and the worst for this container.
- Azure matches Google Cloud on containers and login, and with PostgreSQL it is cheaper than Cloud Run with Cloud SQL in the first year only.
- The database is the weak point of this decision. It does not justify a move.
  Neon keeps the cost at $0 and Cloud SQL costs about $9.40, while deploys, Terraform and telemetry are already built on Google Cloud.
- Kubernetes does not change the result: it costs more than Cloud Run on every provider, and Google is the cheapest.
- The next section compares the database options. Compare the providers again if Google changes the free tier.

## Database: Neon, Cloud SQL or Firestore

- Status: proposed on 2026-12-23. The human decides when the first feature must keep data. Until then the repositories stay in memory.

The app stores nothing yet. It will store companies, employees, booking policies, hotels, rooms and bookings.
These records refer to each other, and two bookings must not take the same last room.
Both backends will read and write the same data ([ADR-8a8a](ADR-8a8a-two-backends-typescript-leads.md)).

### Comparison

| | Neon | Cloud SQL | Firestore |
| --- | --- | --- | --- |
| Type | PostgreSQL | PostgreSQL | Documents |
| Cost at almost no traffic | [$0, a permanent free plan](https://neon.com/pricing) | About $9.40 a month | [$0](https://cloud.google.com/firestore/pricing) |
| Free limits | [1 GB, 100 compute hours and 5 GB of traffic a month](https://neon.com/docs/introduction/plans) per project | None after a 30-day trial | 1 GiB, 50,000 reads and 20,000 writes a day, for one database per project |
| At the limit | Writes fail at 1 GB. The database stops for the rest of the month at 5 GB of traffic | Not applicable | Paid use, because this project has billing enabled |
| While idle | Stops after 5 minutes. The next request waits [a few hundred milliseconds](https://neon.com/docs/connect/connection-latency) more | Runs and costs money. A [stopped instance](https://docs.cloud.google.com/sql/docs/postgres/start-stop-restart-instance) still pays for storage | Nothing runs |
| Where it runs | [AWS, Frankfurt or London](https://neon.com/docs/introduction/regions) | Google Cloud, `europe-west1` | Google Cloud |
| Login from Cloud Run | A password, kept in Secret Manager | [The service account](https://docs.cloud.google.com/sql/docs/postgres/iam-authentication), with no password | The service account, with no password |
| Terraform | [Official provider, in beta](https://neon.com/docs/reference/terraform) | The Google provider, already in use | The Google provider, already in use |
| Local development | A PostgreSQL container in `compose.yaml` | The same | An [emulator](https://docs.cloud.google.com/firestore/native/docs/emulator) that needs Java and keeps no data between runs |
| Restore | [6 hours back](https://neon.com/docs/introduction/plans) on the free plan | Not checked | Not checked |
| Cost of leaving | Low: standard PostgreSQL | Low: standard PostgreSQL | High: the queries and the data model are specific to Firestore |

The drivers do not decide it. On 2026-12-23, `psycopg` and `asyncpg` have packages for Python 3.15, and so does `grpcio`, which Firestore needs.
All three options have a Node.js client.

### Proposal

Use PostgreSQL, and start on Neon's free plan in Frankfurt.

- PostgreSQL fits the data: foreign keys link the records, and the database enforces them for both backends.
  Transactions stop a double booking. Firestore has [transactions](https://docs.cloud.google.com/firestore/native/docs/manage-data/transactions) too, so they do not decide it.
- Neon costs $0 and stops when idle, like Cloud Run.
- The way out is cheap. Moving to Cloud SQL changes the connection and login settings and needs a copy of the data. The queries stay.

Rejected for now:

- Cloud SQL: about $9.40 a month from the first day, over the budget alert of 5 EUR, for an app without users. Its smallest instance has [no SLA](https://cloud.google.com/sql/pricing).
- Firestore: free and inside Google Cloud, so it is the best option if a second vendor is not acceptable.
  But each backend must enforce the links between records in its own code, and leaving it means a rewrite of the repositories.

Risks of the proposal:

- Neon is a second vendor, and holds the data outside Google Cloud. The connection crosses the internet with a password that must be rotated.
- 100 compute hours are 400 hours of the smallest size (0.25 CU), and a month has 730. The uptime check calls `/api/health` every 5 minutes, so that endpoint must not query the database.
- 6 hours of restore history is short. The app needs its own backup before it holds data that matters.

Move to Cloud SQL when the app has real users or personal data, or when it reaches a limit of the free plan.

## Advice for a new side project with Kubernetes

This section is advice from 2026-12-23, not a decision about this app.
The question: which provider is best for a new project that needs an app instance, a database, Kubernetes, and monitoring with logs?

**Google Cloud**: GKE Autopilot, Cloud SQL or Neon for PostgreSQL, and Google Cloud Observability.

| Cost per month, one small container | Google Cloud | AWS | Azure |
| --- | --- | --- | --- |
| Kubernetes, control plane and compute | About $10 | About $86 | About $108 |
| Load balancer, base fee | About $18 ([$0.025 an hour](https://cloud.google.com/load-balancing/pricing)) | About $16 | About $18 ($0.025 an hour) |
| Managed PostgreSQL | About $9 | About $12 plus storage | $0 for 12 months, then about $19 |
| Image registry | $0 up to 0.5 GB | $0 up to 500 MB for one year | About $5 |
| Total | **About $38** | About $115 plus storage | About $131, then about $150 |
| Total with a free PostgreSQL | About $28 with Neon | About $103 with Aurora DSQL | About $131 with Neon |
| Logs, free per month | 50 GiB | 5 GB | 5 GB |
| Collecting logs and metrics from the cluster | [Prometheus metrics](https://cloud.google.com/stackdriver/pricing) cost $0.06 per million samples | [An add-on](https://docs.aws.amazon.com/AmazonCloudWatch/latest/monitoring/install-CloudWatch-Observability-EKS-addon.html) to install | [To enable](https://learn.microsoft.com/en-us/azure/azure-monitor/containers/kubernetes-monitoring-overview) per cluster |

The prices come from the tables above, with the same mix of regions. The totals leave out traffic, public IP addresses, and logs and metrics above the free amount.

Why Google Cloud:

- Kubernetes decides the cost. GKE Autopilot charges for the pod, while EKS and AKS charge for a whole machine, and EKS also for the control plane.
- It has no machines to choose or update, which suits one person.
- It has ten times the free logs of the others.
- Its weak point is the database, and that costs $9 or a second vendor. The gap in Kubernetes cost is about $75 or more.

Before starting:

- Start without Kubernetes if the project does not need it from the first day. Cloud Run with Neon costs about $0, and the same container image runs on GKE later.
- Use Kubernetes from the first day when learning it is a goal of the project.
- Some free amounts belong to the billing account, not to the project. The GKE credit covers one cluster in total, and a new project shares the Cloud Run allowance with this app.
- The $300 credit is for new Google Cloud customers. An existing account may not get it.

Choose another provider when:

- AWS: the project exists to learn AWS or needs one of its services. Without Kubernetes, Lambda with Aurora DSQL costs about $0.
- Azure: the project uses SQL Server, which has a free database there, or Microsoft tools.

### When everything must be free

For a project to learn, with almost no traffic: learn Kubernetes on the laptop, and run the public app without it. The total is $0.

| Need | Free choice | Limit |
| --- | --- | --- |
| Kubernetes | [kind](https://kind.sigs.k8s.io/), a cluster in Docker | Only on the local machine |
| Public app | Cloud Run | 50 active hours a month at 1 vCPU, shared by the billing account |
| Database | Neon or Firestore | 1 GB on Neon, 1 GiB on Firestore |
| Logs | Google Cloud Logging | 50 GiB a month |
| Monitoring in the local cluster | Grafana, with the `otel-lgtm` image of `compose.yaml` | The data is lost with the container |
| Container images | Artifact Registry | 0.5 GB |

This teaches manifests, deployments, services and upgrades. It does not teach managed load balancers or cloud permissions.

GKE is not free. Its monthly credit of $74.40 [covers only the cluster charge](https://docs.cloud.google.com/free/docs/free-cloud-features), not compute or networking.
To practise on it, turn it on only when needed: one small container costs about $0.014 an hour, and a load balancer $0.025.
Ten hours a month cost about $0.40. Delete the containers and the load balancer after each session.

Rejected for a $0 project:

- Oracle Cloud: the only managed Kubernetes found that can run all month for $0. The [basic cluster](https://www.oracle.com/cloud/price-list/) is free.
  So are [2 ARM cores, 12 GB of memory and a load balancer](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm).
  But Oracle can take back idle machines, and a project with almost no traffic is idle. It is the best option if a public cluster that runs all month matters most.
- Kubernetes on the free virtual machine of Google: `e2-micro` has 1 GB of memory, and [k3s needs 2 GB](https://docs.k3s.io/installation/requirements).
- AWS and Azure: the control plane of EKS costs about $73 a month, and the node that AKS needs costs about $108.

A free tier is not a spending limit. Google charges for use above it, so the project needs a budget alert. The free plan of Neon stops instead.

## Consequences

- The kata uses in-memory repositories. Data is lost when the instance scales to zero or restarts.
  `max-instances=1` keeps one consistent view of the data. Persistence is a later ticket.
