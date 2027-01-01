# Agent Notes

This repository is automatically reconciled by Flux every 5 minutes. Before
making changes in this repository, suspend the `flux-system` Kustomization:

```sh
flux suspend kustomization flux-system -n flux-system
```

After the changes are complete, resume it:

```sh
flux resume kustomization flux-system -n flux-system
```

Changes actually need to be committed for Flux to apply them.
Manually force Flux to reconcile the changes with:

```sh
flux reconcile source git flux-system
flux reconcile kustomization flux-system -n flux-system
```
