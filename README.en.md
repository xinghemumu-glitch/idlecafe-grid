# IdleCafe Grid

[中文首页](README.md) · [Project plan (Chinese)](docs/plan.md) · [Milestones](https://github.com/xinghemumu-glitch/idlecafe-grid/milestones) · [Discussions](https://github.com/xinghemumu-glitch/idlecafe-grid/discussions)

What happens to an in-flight inference request when a customer takes seat 38? IdleCafe Grid studies how diskless Windows 10/11 gaming cafés can return GPUs to customers promptly while handling interrupted inference explicitly.

**Offline prototypes only. See the [scheduler](scheduler.py), [scenario calculator](economics.py) and [site](site/index.html).** The repository provides a plan, test protocols and an offline capacity estimator. There is no production worker, public API, or verified performance claim.

## v0.3 offline toolkit

[CPU-only yield trials, replay, routing and benchmark reports](docs/toolkit.md) · [Stage, protocol and measurement checks](tools/validation.md) · [Architecture review](docs/architecture-review.md). Synthetic examples do not establish GPU performance.

## Research scope

- One site, 50–100 mixed NVIDIA desktops, 16 GiB RAM per seat, 1 Gbps access and 10 Gbps uplinks. Start on authorized, isolated test machines with synthetic inputs.
- Fix the model to [DeepSeek-V4.1-Flash-1214](docs/evidence.md). Report each precision separately. Verify a static, complete instance before attempting dynamic replacement. Route whole requests between sites.
- Local stop takes priority over remote scheduling. Unknown session state, monitoring failure or customer arrival must stop work. A locked screen or idle keyboard does not authorize compute.
- Report time to first token, accepted throughput, frame times, cold starts, interrupted requests and time to recover. Failed experiments are welcome.

## Try the estimator

Python 3.10+, standard library only. Each group is a count and a usable memory budget per device in GiB, after reserves.

```powershell
python tools/capacity.py --pool 40x6 20x14 --uplink-gbps 10 --desktop-gbps 1
python -m unittest discover -s tests
```

The result is a capacity screen, not a benchmark. It does not probe devices or download weights.

## Participate

[Join the first design review](https://github.com/xinghemumu-glitch/idlecafe-grid/discussions/11) · [Share a seat transfer scenario](https://github.com/xinghemumu-glitch/idlecafe-grid/issues/1) · [Review the capacity estimates](https://github.com/xinghemumu-glitch/idlecafe-grid/issues/2)

[Propose a design](https://github.com/xinghemumu-glitch/idlecafe-grid/issues/new?template=proposal.yml), [report an experiment](https://github.com/xinghemumu-glitch/idlecafe-grid/issues/new?template=experiment.yml), or [join a discussion](https://github.com/xinghemumu-glitch/idlecafe-grid/discussions). English and Chinese contributions are welcome. Use anonymous configurations and synthetic data only. Never post customer data, site identifiers or credentials. [Report security concerns privately](SECURITY.md).

Original code and documentation are licensed under [Apache-2.0](LICENSE). Third-party models, drivers and café software retain their own terms.
