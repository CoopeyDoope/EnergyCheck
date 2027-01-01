# EnergyCheck

Home energy, appliance and broadband costs, with advice on when to switch.

- `docs/` is the app, served by GitHub Pages. No build step.
- `jobs/` is the daily job, run by `.github/workflows/daily.yml` at 07:17 and 11:43 UTC. It updates the price cap, reads the smart meter through Bright, and sends phone alerts.
- The `data` branch holds what the app and job share. `market.json` and `status.json` are plain. `state.json` and `usage.json` are encrypted with your passphrase.

## Setup

1. **Pages:** Settings > Pages > Deploy from a branch > `main`, `/docs`.
2. **Secrets:** Settings > Secrets and variables > Actions. Add `BRIGHT_USERNAME`, `BRIGHT_PASSWORD` and `DATA_PASSPHRASE`.
3. **App:** open it, add it to your Home Screen, then use Meters > Connections.

The sync token should be fine-grained, limited to this repo, with only Contents read and write.

## Keep in mind

- The repo is public. Your data is only as safe as the passphrase, so make it long. Old encrypted versions stay in the history.
- If you change `DATA_PASSPHRASE`, delete `state.json` and `usage.json` from the `data` branch first. Save a copy in the app before you do.
- Broadband deals and forecasts in `market.json` are updated by hand. The price cap updates itself.

Run the tests with `python -m unittest discover -s jobs`.

Price cap data: [UtilityPrices](https://utilityprices.co.uk), from Ofgem, CC BY 4.0. Contains public sector information licensed under the Open Government Licence v3.0.
