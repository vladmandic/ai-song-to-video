# PLAN-13: new-project provider input modes (validated/manual)

status: done

Expands the new-project form's online render backend with two sub-modes for
how the provider/model/resolution/aspect values are entered:

- **validated** (default): `web/src/providers.ts` catalogs the models the app
  has validated (pixverse v7; the nine vidlab reference models; the six kie
  reference-to-video slugs - mirroring `cli.vidlab.MODEL_LIMITS` /
  `cli.kie.MODEL_LIMITS`, MODELS.md). The provider, model, resolution and
  aspect-ratio fields become dropdowns limited to those caps; every
  provider/model pick snaps resolution/aspect to values the resolved model
  accepts (kept when still valid), so a created season can never carry a
  combination the provider refuses.
- **manual**: the current free-form text fields, unchanged; switching to
  validated snaps any free-form values into the catalog.

The sub-mode is form-state only (not sent to the API); the init request shape
is unchanged. `web/src/providers.test.ts` covers the catalog structure and the
snap helpers.