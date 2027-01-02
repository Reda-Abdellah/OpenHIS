# Démarrage rapide — d'un VPS 8 Go nu à un hôpital qui tourne en ~30 minutes

Ce guide part d'un serveur Ubuntu vierge et aboutit à une plateforme OpenHIS
fonctionnelle : portail, dossier patient (OpenMRS), laboratoire (OpenELIS),
index patient maître, passerelle HL7 et tableau de bord d'administration.

Budget temps indicatif :

| Étape | Durée |
|---|---|
| Prérequis système (Docker + Python 3.11) | ~5 min |
| Clonage + installation de la CLI `opm` | ~3 min |
| Assistant `opm init` (secrets, profils, rendu infra) | ~2 min |
| Premier `make up` (téléchargement des images) | ~15–20 min |
| Vérification (`make health`, `make e2e`) | ~2 min |

---

## 1. Prérequis

| Composant | Version minimale |
|---|---|
| Ubuntu (ou équivalent) | 22.04 |
| Docker Engine | 26 |
| Plugin Docker Compose | 2.20 |
| Python | 3.11 (+ paquet `python3.11-venv`) |
| RAM disponible | 8 Go (voir le tableau des profils ci-dessous) |
| Disque disponible | 15 Go |

```bash
# Python 3.11 + venv (Ubuntu/Debian)
sudo apt install python3.11 python3.11-venv
```

Pour Docker, suivez la documentation officielle
(<https://docs.docker.com/engine/install/>) et vérifiez :

```bash
docker --version            # >= 26
docker compose version      # >= 2.20
```

---

## 2. Cloner et installer la CLI

```bash
# 1. Cloner le dépôt
git clone https://github.com/Reda-Abdellah/OpenHIS.git
cd OpenHIS

# 2. Environnement virtuel Python 3.11
python3.11 -m venv venv_openhis
source venv_openhis/bin/activate

# 3. Installer les dépendances de la CLI, le SDK et la CLI elle-même
pip install -r platform/requirements.txt
pip install -e libs/openhis_sdk
pip install -e platform

# 4. Vérifier l'installation
opm --version
opm --help
```

> `opm` est désormais disponible comme commande installée. L'invocation
> `python platform/opm.py …` reste équivalente.

---

## 3. Initialiser la plateforme — `opm init`

L'assistant de premier lancement fait tout le travail de configuration :

- **adresse de la plateforme** : `https://` suivi du nom ou de l'adresse IP du
  serveur, ou `http://localhost` pour un essai sur ce seul ordinateur
  (voir [l'adresse de la plateforme](#ladresse-de-la-plateforme)) ;
- choix des profils à activer (avec estimation RAM) ;
- génération de **secrets forts** pour chaque mot de passe et secret client
  Keycloak (rien ne reste à la valeur sentinelle `CHANGE_ME_BEFORE_DEPLOY`) ;
- écriture du fichier `.env`, que seul votre compte peut lire ;
- rendu de `infra/nginx/nginx.conf` et des gabarits d'infrastructure
  porteurs de secrets (realm Keycloak, …) ;
- validation du `.env` écrit sur disque (valeurs vides, faibles ou
  sentinelles ⇒ échec explicite).

```bash
# Mode interactif (recommandé)
opm init

# Mode non interactif : tous les secrets sont auto-générés puis validés
opm init --non-interactive --public-url https://192.168.1.10
```

Pour fournir certains secrets vous-même en mode non interactif, utilisez les
variables d'environnement `OPENHIS_POSTGRES_PASS`, `OPENHIS_ADMIN_PASS`,
`OPENHIS_KEYCLOAK_PASS`, `OPENHIS_KEYCLOAK_SECRET` (ou les drapeaux
`--postgres-pass`, `--admin-pass`, `--keycloak-pass`, `--keycloak-secret`).

> **Alternative manuelle** : `cp .env.example .env` puis édition à la main.
> Dans ce cas vous DEVEZ remplir `KEYCLOAK_ADMIN_PASSWORD` et remplacer toutes
> les valeurs `CHANGE_ME_BEFORE_DEPLOY` vous-même, puis lancer
> `opm render-infra` et `opm nginx` — `opm init` est la voie sûre.

### L'adresse de la plateforme

Tout le personnel doit utiliser **la même adresse**, celle donnée à `opm init` :
la connexion ne fonctionne que sur elle.

- `https://his.monhopital.org` ou `https://192.168.1.10` : utilisable depuis tous
  les postes qui joignent le serveur. nginx sert le HTTPS sur le port 443 ;
  ouvrez les ports 80 et 443 dans le pare-feu. Un nom doit être connu des
  postes (DNS de l'hôpital).
- `http://localhost` : cet ordinateur seulement.
- `http://` suivi d'autre chose est refusé : les navigateurs interdisent la
  connexion sans HTTPS, et les données médicales circuleraient en clair.

**Certificat.** Sans certificat dans `infra/ssl/`, `opm init` en crée un
auto-signé, valable un an : chaque navigateur affiche alors un avertissement.
Pour l'éviter, remplacez `infra/ssl/tls.crt` et `infra/ssl/tls.key` par un
certificat reconnu par les postes, puis lancez `opm nginx`.

**Changer d'adresse** plus tard, sans toucher aux mots de passe ni aux données :

```bash
opm set-address https://his.monhopital.org
make up          # OpenMRS et OpenELIS redémarrent : plusieurs minutes
```

**Derrière un répartiteur de charge** qui fait déjà le HTTPS, donnez son adresse
et envoyez-le vers le port 80 du serveur, avec les en-têtes `Host` (inchangé) et
`X-Forwarded-Proto: https`.

Les secrets générés ne sont jamais affichés ; ils sont consultables dans le
`.env` (par exemple `grep ADMIN_PASS .env` pour le mot de passe du tableau
de bord d'administration).

---

## 4. Choisir les profils selon votre RAM

Les profils sont des surcouches Docker Compose : un profil non activé ne
consomme rien.

| Profil | Services ajoutés | RAM estimée |
|---|---|---|
| `base` (toujours actif) | postgres, redis, nginx, keycloak, mpi, integration-hub, hl7, admin | 1,5 Go |
| `emr` | OpenMRS O3 (dossier patient + API FHIR R4) | +2,4 Go |
| `laboratory` | OpenELIS Global 2 (laboratoire + API FHIR R4) | +2,5 Go |
| `erp` | Odoo, avec l'application Inventaire (stock de la pharmacie) | +0,5 Go |
| `imaging` | Orthanc PACS + visionneuse OHIF + RIS + IA | +0,5 Go, et 2 Go par analyse IA en cours |
| `analytics` | Tableau de bord analytique + portail patient | +256 Mo |

**Sur un VPS 8 Go**, la combinaison recommandée est :

```
OPENHIS_PROFILES=emr,laboratory,analytics
```

soit 6,6 Go pour les services, le reste pour l'OS et Docker. Ajoutez 2 Go de
swap, pour les moments chargés. Avec `imaging` ou `erp` en plus, prévoyez 16 Go.

Ces valeurs sont mesurées avec les limites de mémoire de `.env` (`OPENMRS_MAX_HEAP`
et suivantes), faites pour un serveur de 8 Go. Avec plus de mémoire et beaucoup
d'utilisateurs, augmentez d'abord celle d'OpenMRS.

`opm init` écrit votre choix dans `.env` ; vous pouvez le modifier à tout
moment avec `opm enable` / `opm disable`.

---

## 5. Démarrer et vérifier

```bash
# Démarrer (les profils actifs sont lus depuis .env)
make up
# ou en forçant les profils pour cette invocation :
OPENHIS_PROFILES=emr,laboratory,analytics make up
```

Le premier démarrage télécharge les images (~15–20 min selon le réseau).
Ensuite :

```bash
make ps          # conteneurs et état
make health      # statut healthy/unhealthy de chaque service
```

Attendez que les services affichent `(healthy)` — OpenMRS est le plus long
(plusieurs minutes au premier lancement, le temps d'initialiser sa base).

### URLs par défaut

Tout passe par nginx. Remplacez `http://localhost` par l'adresse donnée à
`opm init`.

| Service | URL |
|---|---|
| Portail | `http://localhost/` |
| Tableau de bord admin | `http://localhost/admin/` |
| Keycloak | `http://localhost/keycloak/` |
| MPI (index patient) | `http://localhost/mpi/` |
| Integration Hub (docs API) | `http://localhost/integration-hub/docs` |
| Passerelle HL7 | `http://localhost/hl7/` |
| OpenMRS O3 (profil `emr`) | `http://localhost/openmrs/spa/` |
| OpenELIS (profil `laboratory`) | `http://localhost/OpenELIS-Global/` |
| Analytics (profil `analytics`) | `http://localhost/analytics/` |
| Portail patient (profil `analytics`) | `http://localhost/patient-portal/` |

Identifiants : ceux de votre `.env` (`ADMIN_USER` / `ADMIN_PASS` pour le
tableau de bord ; `KEYCLOAK_ADMIN` / `KEYCLOAK_ADMIN_PASSWORD` pour
Keycloak).

> Le port MLLP **2575** (HL7 v2) est **fermé** aux autres ordinateurs par défaut.
> Pour l'ouvrir aux automates ou aux logiciels de l'hôpital, écrivez
> `OPENHIS_MLLP_PORT=2575` dans `.env`, puis lancez `make up`. Lisez d'abord
> l'avertissement de `.env.example` : ce protocole n'a ni chiffrement ni mot de
> passe, il faut un pare-feu restreint ou un proxy TLS.
>
> Dans l'autre sens, la passerelle peut envoyer chaque résultat validé dans OpenELIS
> à un autre logiciel de l'hôpital : écrivez son adresse dans `ORU_MLLP_HOST` et
> `ORU_MLLP_PORT`. Par défaut, rien n'est envoyé.

### Validation de bout en bout

Les scénarios V&V (identité patient, flux labo, RBAC, plan admin, HL7, …)
s'exécutent contre la pile vivante en ~3 minutes. Ils créent des patients
fictifs et redémarrent des services : ne les lancez pas sur un site en service.

```bash
pip install pytest httpx     # une seule fois, dans le venv
make e2e                     # ou : pytest tests/e2e --e2e -v
```

Lisez la ligne de synthèse `N passed, M xfailed, K skipped` : des `xfailed`
sont des défauts connus et tracés — seul un `FAILED` est une régression.

---

## 6. Exploitation au quotidien

Pour passer un site à la version 0.8.2, depuis la 0.7, la 0.8.0 ou la 0.8.1 : [upgrading-to-0.8.md](upgrading-to-0.8.md) (en anglais).
Ne relancez jamais `opm init` sur un site existant : il remplace tous les mots de passe.

```bash
opm status                       # profils actifs + santé des services
opm enable imaging               # activer un profil (régénère nginx, démarre)
opm disable erp                  # désactiver un profil
opm upgrade emr                  # mise à niveau glissante, service par service

make logs-service SVC=admin      # suivre les journaux d'un service
make restart SVC=mpi             # redémarrer un service
make down                        # arrêter la pile (conserve les volumes)
```

### Être prévenu d'une panne

Le tableau de bord montre l'état de chaque application. Pour recevoir aussi un message quand l'une d'elles est arrêtée
depuis 5 minutes, puis quand elle est de retour, écrivez dans `.env` l'adresse d'un webhook entrant de Mattermost, Slack ou
Google Chat, puis lancez `make up` :

```bash
OPENHIS_ALERT_WEBHOOK=https://…
```

Un message part aussi quand il reste moins de 10 % de place sur le disque : plein, il arrête les bases de données. Copiez
ailleurs puis supprimez les anciennes sauvegardes, et lancez `docker image prune` et `docker builder prune`, qui retirent
ce que les versions précédentes ont laissé.

Si c'est le serveur entier qui s'arrête, ou son accès à Internet, aucun message ne part : faites aussi vérifier
`<adresse du site>/health` par un autre ordinateur.

### Sauvegardes

```bash
make backup                              # dump à chaud : bases + volumes nommés
make backup ARGS="--dry-run"             # afficher le plan sans rien exécuter
make backup ARGS="--cold --keycloak-export"   # arrêt complet + export du realm
make restore BACKUP=backups/<horodatage>      # restauration (confirme avant d'écraser)
```

Les sauvegardes atterrissent dans `./backups/<horodatage-UTC>/` avec un
manifeste sha256. Seuls root et le compte qui les a créées peuvent les lire, les
copier ailleurs ou les restaurer — détails dans `scripts/README.md`.

**Copiez-les sur un autre ordinateur** : une sauvegarde qui reste sur le serveur est
perdue avec lui. Elle contient les patients, mais aussi `.env`, donc tous les mots de
passe : protégez la copie.

**Si le serveur est perdu**, une sauvegarde suffit pour refaire le site ailleurs :
étapes 1 et 2 de ce guide, puis `make restore BACKUP=<copie>`, **sans** `opm init`
(voir *On a new machine* dans [`scripts/README.md`](../scripts/README.md)). Faites
l'essai une fois, sur un autre ordinateur, avant d'en avoir besoin.

---

## 7. Passage en production

Il n'y a pas de mode à activer : `make up` démarre la même pile pour un essai et
pour un hôpital. Avant toute donnée patient réelle :

1. **Adresse** — donnez à la plateforme son
   [adresse `https://`](#ladresse-de-la-plateforme).

2. **Certificat TLS** — remplacez le certificat auto-signé de `infra/ssl/` par
   un certificat émis par une AC ou par l'autorité de l'hôpital.

3. **Catalogue du laboratoire** (profil `laboratory`) — une analyse prescrite
   dans OpenMRS arrive dans OpenELIS si une analyse active y porte le même code
   LOINC ; sinon OpenELIS la rejette, et le journal d'audit de l'integration-hub
   le dit (`order_rejected`). Dans le catalogue fourni, 36 analyses sur 180 ont un
   code. Complétez les autres dans OpenELIS : *Admin → Test Management → Modify
   tests*.

   Au retour, le résultat s'affiche dans OpenMRS si son dictionnaire a un concept
   avec ce code LOINC, la même unité et, pour un nombre à virgule, les décimales
   autorisées. Dans le dictionnaire fourni, c'est le cas de l'hémoglobine ; le VGM,
   les lymphocytes (%) et les monocytes (%) n'y acceptent que des nombres entiers,
   et les autres analyses chiffrées n'ont pas de concept. Le journal d'audit dit
   pour chaque résultat ce qui manque (`result_route_failed`,
   `value_route_failed`). Complétez le dictionnaire dans OpenMRS, puis appelez
   `POST /integration-hub/api/atomfeed/trigger` : les résultats refusés repartent.
   Les réponses choisies dans une liste (positif, négatif…) ne passent pas : elles
   se lisent dans OpenELIS.

4. **Dérouler la checklist de sécurité** —
   [`docs/explaining_the_project/security.md`](explaining_the_project/security.md) :
   secrets, durcissement Keycloak, MLLP/HL7, Redis, TLS/réseau, sauvegardes.

---

## En cas de problème

- `make health` montre un service `unhealthy` → `make logs-service SVC=<nom>`.
- `.env` incomplet ou secrets faibles → sur un site neuf, relancez `opm init`. Sur un site
  existant, complétez `.env` à la main puis lancez `opm render-infra`.
- Référence complète des commandes, URLs et API : [`README.md`](../README.md).
