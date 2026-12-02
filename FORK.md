# Fork rjullien/myelectricaldata_import — règles de suivi

Fork de [`MyElectricalData/myelectricaldata_import`](https://github.com/MyElectricalData/myelectricaldata_import)
(upstream abandonné depuis janvier 2026, API Enedis V5 coupée fin novembre 2026).
Suivi par le `ForkUpstreamMonitor` du CRM Home Assistant comme les autres forks
(`ha-tplink-deco`, `Irrigation-V5`, `tuya-local`, `melcloudhome`).

## Convention de version à 4 digits — `X.Y.Z.N`

- `X.Y.Z` = version upstream de base (ici `0.13.4`, dernière release upstream).
- `N` = compteur de releases du fork sur cette base, incrémenté à chaque release.
- `0.13.4.1` = lignée alexbelgium (son add-on patchait `0.13.4`) — jamais taguée ici.
- `0.13.4.2` = première release du fork (adaptation Conso API V2 + packaging add-on).

La version est portée à trois endroits, à bumper ensemble à chaque release :

1. `src/__version__.py` (`VERSION`) — affichée par l'application.
2. `pyproject.toml` (`version`) — upstream utilisait python-semantic-release ;
   le fork versionne **à la main** (pas de CI semantic-release).
3. `enedisgateway2mqtt/config.yaml` (`version`) — version vue par le supervisor HA,
   c'est elle qui déclenche la proposition de mise à jour de l'add-on.

## Cycle de release

1. Merger les évolutions dans `main`.
2. Bumper les 3 versions ci-dessus + `FORK_COMMIT` dans
   `enedisgateway2mqtt/Dockerfile` (commit épinglé dont le `src/` est embarqué
   dans l'image — le pin ne peut pas pointer sur son propre commit, le bumper
   dans un commit séparé après push).
3. Taguer `vX.Y.Z.N` et pousser le tag.
4. HA propose la mise à jour de l'add-on ; le build est local sur le NUC.

## Sync upstream — préserver l'ancestry

Le moniteur compare par **ancestry** (`upstream@tag...main`), pas par contenu :

- Sync = merge du tag upstream avec `git merge --no-ff <tag>` — **jamais** de
  squash, rebase ou force-push.
- Si des changements upstream sont portés à la main : `git merge -s ours <tag>`
  pour enregistrer l'ancestry.
- Sync terminée quand `git rev-list --left-right --count <tag>...origin/main`
  affiche `0 <ahead>`.

En pratique upstream est mort : le compare restera à `behind 0` sauf résurrection
du projet — c'est précisément ce que le moniteur détecterait.

## Divergences du fork (vs upstream 0.13.4)

| Divergence | Pourquoi |
|---|---|
| `src/models/conso_adapter.py` + câblage `query.py` | API Enedis V5 morte → traduction vers Conso API V2 (Mesure synchrone) |
| Fenêtres d'import 6h-11h30 / 17h-20h + budget 6 appels/PDL/jour (`jobs.py`, `conso_adapter.py`) | Règles anti-abus Conso API — blocage IP de plusieurs mois sinon |
| Backfill borné à 180 jours, requêtes longues découpées (`query_detail.py`) | Quota Enedis brûlé par les réimports géants de 3 ans |
| Circuit breaker quota `900804` + détection blocage IP | Un seul quota-par-jour ; cascade = famine |
| Export MQTT : `subscribed_power` nullable (`export_mqtt.py`) | Contrats de production (Gilette) sans puissance souscrite — plantage |
| Timeout websocket 300 s (`export_home_assistant_ws.py`) | Export Énergie mourrait sur les gros batches |
| Packaging add-on `enedisgateway2mqtt/` | Build local depuis ce fork, **sans** déclarations `devices`/`udev` — la cause de la boucle de récréation supervisor toutes les 2 h |
| Compteurs sans token désactivables proprement | Camille/Marguerite en attente de consentement Enedis |

Détail complet : [PR #1](https://github.com/rjullien/myelectricaldata_import/pull/1).

## Production

Roquefort fait tourner l'add-on « MyElectricalData (fork Conso API V2) » construit
depuis ce repo. Données réelles dans PostgreSQL + `/config/myelectricaldata/` —
jamais dans l'image. L'ancien add-on alexbelgium est désinstallé (2026-12-02).
Auto-update upstream **désactivée** : la 2.16.0 d'alexbelgium est une migration
breaking vers `myelectricaldata_new` (nouvelle base, nouveaux topics MQTT) —
ne jamais l'activer.
