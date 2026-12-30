# Bucket Helper

[🇫🇷](https://github.com/warith-harchaoui/bucket-helper/blob/main/LISEZMOI.md) · [🇬🇧](https://github.com/warith-harchaoui/bucket-helper/blob/main/README.md)

[![CI](https://github.com/warith-harchaoui/bucket-helper/actions/workflows/ci.yml/badge.svg)](https://github.com/warith-harchaoui/bucket-helper/actions/workflows/ci.yml) [![License: BSD-3-Clause](https://img.shields.io/badge/License-BSD%203--Clause-blue.svg)](https://github.com/warith-harchaoui/bucket-helper/blob/main/LICENSE) [![Python](https://img.shields.io/badge/python-3.10%2B-blue.svg)](#)

`Bucket Helper` fait partie d'une collection de bibliothèques appelée `AI Helpers`, développée pour bâtir des applications d'intelligence artificielle : chaque bibliothèque est publiée sur PyPI derrière sa propre CI verte (pytest puis ruff, les deux bloquants) et versionnée sémantiquement à chaque publication.

Fonctions utilitaires pour **AWS S3** et tout **stockage objet compatible S3** : MinIO, Backblaze B2 (API S3), DigitalOcean Spaces, Cloudflare R2, Wasabi. Bâti sur [boto3](https://boto3.amazonaws.com/v1/documentation/api/latest/index.html). Même forme que [sftp-helper](https://github.com/warith-harchaoui/sftp-helper) : un loader `credentials()`, les opérations CRUD habituelles (`upload` / `download` / `delete` / `exists` / `list_prefix`) et un context manager `remote_tempfile` pour le stage-and-share.

Laissez une [⭐️](https://github.com/warith-harchaoui/bucket-helper) sur GitHub si mon aide le mérite.

Le stockage objet range les fichiers comme des blocs plats puis adressables — un bucket avec une clé, par exemple `my-bucket/folder/file.txt` — plutôt que dans une arborescence de dossiers sur un disque dur. Rien à créer à l'avance, aucune limite au nombre de fichiers qui s'accumulent au même endroit, chaque objet accessible directement depuis une URL.

Amazon Web Services a construit la première version populaire de ce principe : le service de stockage simple (_Simple Storage Service_, S3), dont le protocole est devenu la norme de fait. MinIO, Backblaze B2, DigitalOcean Spaces, Cloudflare R2 puis Wasabi parlent tous la même API S3. `bucket-helper` fonctionne donc sans changement contre n'importe lequel d'entre eux : seule l'URL du point de terminaison change.

[🌍 AI Helpers](https://deraison.ai/ai-helpers)

[![logo](https://raw.githubusercontent.com/warith-harchaoui/bucket-helper/main/assets/logo.png)](https://deraison.ai/ai-helpers)

## La promesse

**Distant par conception.** `bucket-helper` existe pour déplacer des données
vers et depuis le stockage objet *de votre choix* : AWS ou tout point de
terminaison compatible S3 que vous lui indiquez (y compris une instance MinIO
sur votre propre réseau). Il n'est donc volontairement **pas** local-first et
ne fournit **aucune interface graphique**. Pour un distant joint en SFTP
plutôt qu'en S3, utilisez `sftp-helper` ; pour télécharger un média depuis une
URL, utilisez `youtube-helper`.

Cette portée distante est justement l'endroit où « éprouvé en production » doit se vérifier plutôt que se proclamer.

Une CI bloquante tourne à chaque envoi : la suite de tests exerce le client S3 contre un S3 simulé par moto, ensuite ruff vérifie le style. Rien ne fusionne sur `main` si le passage est rouge.

Le paquet a déjà connu quatorze versions sémantiques publiées sur PyPI, de `v0.2.2` jusqu'à la `v1.3.3` actuelle — l'historique complet se lit avec `git tag`. Il dépend d'`os-helper`, le petit socle commun à toute la suite AI Helpers pour la journalisation puis la gestion de fichiers ; rien ici ne réinvente cette couche.

## Documentation

[💻 Documentation](https://deraison.ai/ai-helpers/docs/bucket-helper-doc/)

[🗺️ Paysage](https://github.com/warith-harchaoui/bucket-helper/blob/main/PAYSAGE.md)

[📋 Exemples](https://github.com/warith-harchaoui/bucket-helper/blob/main/EXEMPLES.md)

[🎯 Déclencheurs](https://github.com/warith-harchaoui/bucket-helper/blob/main/TRIGGERS.md)

## Fonctionnalités

- **CRUD** contre AWS S3 ou tout point de terminaison compatible S3 :
  `upload`, `download`, `delete`, `exists`, `list_prefix`.
- **Lots et dossiers** : `upload_many` / `download_many` déplacent une liste
  de fichiers sous une seule barre de progression, avec les noms et l'ordre
  d'arguments de sftp-helper. `upload` d'un dossier ou `download` d'un préfixe
  terminé par `/` déplace une arborescence entière
  ([détails](#lots-dossiers-et-taille-des-morceaux)).
- **Des morceaux taillés pour chaque transfert**, proportionnés à l'objet puis
  au débit mesuré, envoyés l'un après l'autre sur l'unique connexion partagée.
- **Reprise, nouvelles tentatives, vérification** : un téléchargement coupé
  repart des octets déjà sur le disque, un envoi coupé n'expédie que les
  morceaux qui manquent à S3. `retries=3` couvre les erreurs réseau, tandis
  que `download(..., sha256=...)` contrôle le résultat
  ([détails](#reprise-nouvelles-tentatives-et-sha-256)).
- **Écrire une fois, ne jamais écraser** : `upload(..., if_absent=True)` envoie une
  écriture conditionnelle S3 (`If-None-Match: *`) et lève `FileExistsError` quand la clé
  porte déjà un objet ; pour un stockage adressé par le contenu et deux écrivains concurrents.
- **Fonctionne avec n'importe quel fournisseur compatible S3** : MinIO,
  Backblaze B2 (API S3), DigitalOcean Spaces, Cloudflare R2, Wasabi, en
  pointant l'identifiant `s3_endpoint_url` dessus ; aucun changement de code par
  fournisseur.
- **Chargeur d'identifiants** (`credentials`) résolvant un fichier JSON / YAML,
  puis `.env`, puis les variables d'environnement, dans cet ordre de repli.
- **Context manager `remote_tempfile`** pour le stage-and-share : upload,
  retourne l'objet, suppression automatique à la sortie du bloc, aucun
  nettoyage manuel.
- **Quatre surfaces, un seul comportement** : bibliothèque Python, CLI click,
  surface HTTP FastAPI (extra `[api]`) et serveur MCP (extra `[mcp]`). Voir la
  [section multi-surface](#exposition-multi-surfaces).
- **Image Docker** livre le serveur HTTP prêt à l'emploi.

## Comment ça marche

![Comment bucket-helper fonctionne : des identifiants en entrée, des objets dans le stockage que vous avez choisi en sortie](https://raw.githubusercontent.com/warith-harchaoui/bucket-helper/main/assets/diagrams/comment-ca-marche.png)

## Installation

**Prérequis** : **Python 3.10 ou plus récent** et **git**, multiplateforme :

- 🍎 **macOS** ([Homebrew](https://brew.sh)) : `brew install python git`
- 🐧 **Ubuntu/Debian** : `sudo apt update && sudo apt install -y python3 python3-pip git`
- 🪟 **Windows** (PowerShell) : `winget install Python.Python.3.12 Git.Git`

On recommande de travailler dans un environnement Python. Si vous ne savez pas en créer un, voir [🥸 Tech tips](https://deraison.ai/4ml/#install).

### Depuis PyPI (recommandé)

```bash
# Bibliothèque principale (loader credentials + CRUD + remote_tempfile)
pip install bucket-helper

# Surfaces optionnelles
pip install "bucket-helper[api]"       # surface HTTP FastAPI
pip install "bucket-helper[mcp]"       # serveur MCP (entraîne [api])
```

### Depuis les sources (sans PyPI)

```bash
git clone https://github.com/warith-harchaoui/bucket-helper.git
cd bucket-helper
pip install -e .

# Surfaces optionnelles
pip install -e ".[api]"
pip install -e ".[mcp]"
```

La CLI est livrée avec l'installation de base.

## Configuration

Le paquet PyPI ne contient pas de modèle : ce bloc écrit `settings.yaml` (copie de [`settings.yaml.example`](https://github.com/warith-harchaoui/bucket-helper/blob/main/settings.yaml.example), présent dans le dépôt). Remplissez-le ensuite sur place ; dans un clone, `settings.yaml` est gitignored, donc pas de secret committé par accident.

```bash
cat > settings.yaml <<'YAML'
# S3-compatible object storage credentials. Copy to settings.yaml and fill in —
# settings.yaml is gitignored so real secrets never get committed.

# Required
s3_access_key: "AKIA-DUMMY-ACCESS-KEY"   # access key ID
s3_secret_key: "your-secret-access-key-here"   # secret access key
s3_bucket: "my-bucket"   # default bucket name
s3_https: "https://my-bucket.s3.eu-west-3.amazonaws.com"   # base public URL for built objects (used by remote_tempfile)

# Optional
s3_region: "eu-west-3"   # AWS region; irrelevant for path-style MinIO etc.
s3_endpoint_url: ""   # custom endpoint for S3-compatible storage (MinIO, R2, B2, Spaces, Wasabi); empty = AWS S3
s3_prefix: ""   # default key prefix, path-like (e.g. "uploads")
s3_use_path_style: "false"   # "true" to force path-style addressing (typical for MinIO with custom domains)
s3_verify_ssl: "true"   # "false" to disable TLS verification (dev MinIO with self-signed cert, use sparingly)
YAML
```

Vous pouvez aussi écrire du JSON plutôt que du YAML, utiliser un `.env` ou définir des variables d'environnement : `bucket-helper` les essaie dans cet ordre via `os_helper.get_config`. Clés requises :

```json
{
  "s3_access_key": "AKIA...",
  "s3_secret_key": "...",
  "s3_bucket":     "my-bucket",
  "s3_https":      "https://my-bucket.s3.eu-west-3.amazonaws.com"
}
```

Clés optionnelles :

| Clé | Défaut | Notes |
|---|---|---|
| `s3_region` | `"us-east-1"` | Région AWS ; cosmétique pour MinIO / R2 |
| `s3_endpoint_url` | vide (= AWS S3) | À renseigner pour les backends S3-compatibles : voir tableau ci-dessous |
| `s3_prefix` | vide | Préfixe par défaut ajouté par `upload(...)` quand aucune destination n'est fournie, ainsi que par `remote_tempfile` |
| `s3_use_path_style` | `"false"` | Forcer l'adressage path-style (`endpoint/bucket/key` plutôt que `bucket.endpoint/key`). Typique pour MinIO avec domaines custom. |
| `s3_verify_ssl` | `"true"` | À désactiver uniquement en dev MinIO avec certs auto-signés |

Dans l'environnement, chaque clé se lit sous son nom en majuscules (`S3_BUCKET`,
`S3_ENDPOINT_URL`) ou tel quel (`s3_bucket`).

## URLs d'endpoint pour les stockages S3-compatibles courants

Mettez `s3_endpoint_url` à :

| Fournisseur | Endpoint |
|---|---|
| **AWS S3** | laisser vide / non défini |
| **MinIO** | `http://minio.example.com:9000` (ou `https://...` avec TLS) |
| **DigitalOcean Spaces** | `https://nyc3.digitaloceanspaces.com` (région dans le sous-domaine) |
| **Cloudflare R2** | `https://<account_id>.r2.cloudflarestorage.com` |
| **Backblaze B2 (API S3)** | `https://s3.<region>.backblazeb2.com` |
| **Wasabi** | `https://s3.<region>.wasabisys.com` |
| **Scaleway** | `https://s3.<region>.scw.cloud` (`fr-par`, `nl-ams`, `pl-waw`) — `scaleway_endpoint(region)` |

## Prise en main rapide

Pour le catalogue complet d'exemples (uploads / téléchargements / listages, endpoints S3-compatibles tels que MinIO / R2 / B2 / Spaces / Wasabi, clés distantes temporaires à nettoyage automatique, miroir avec sftp-helper), voir [📋 EXEMPLES.md](https://github.com/warith-harchaoui/bucket-helper/blob/main/EXEMPLES.md).

Pas de compte S3 ? Un MinIO local permet d'essayer (identifiants par défaut `minioadmin`). MinIO a cessé de publier son image communautaire en 2026, en archivant le code source du projet. Le bloc suivant compile la dernière version communautaire (2025-10-15) depuis ce code, en vingt à trente minutes. Cette version ne reçoit plus de correctif de sécurité : réservez-la aux essais locaux. Sur macOS, `brew install minio` puis `minio server ./minio-data` donne la même version.

```bash
docker build -t minio-local - <<'EOF'
FROM golang:1.24 AS build
RUN CGO_ENABLED=0 go install github.com/minio/minio@RELEASE.2025-10-15T17-29-55Z
FROM debian:stable-slim
COPY --from=build /go/bin/minio /usr/local/bin/minio
ENTRYPOINT ["minio"]
EOF
docker run -d --name minio -p 9000:9000 minio-local server /data
```

```python
import bucket_helper as bh

# Identifiants : un dict, ou bh.credentials("settings.yaml") qui lit le fichier, puis .env, puis l'environnement
cred = {
    "s3_access_key": "minioadmin",
    "s3_secret_key": "minioadmin",
    "s3_bucket": "my-bucket",
    "s3_https": "http://localhost:9000/my-bucket",
    "s3_endpoint_url": "http://localhost:9000",
    "s3_use_path_style": "true",
}
bh.make_bucket("my-bucket", cred)

# Uploader un fichier local
with open("local.txt", "w") as handle:
    handle.write("hello")
uri = bh.upload("local.txt", cred, "folder/uploaded.txt")
# uri == "s3://my-bucket/folder/uploaded.txt"

assert bh.exists(uri, cred)

# Télécharger
bh.download(uri, "downloaded.txt", cred)

# Lister (au plus max_keys clés, 1000 par défaut)
for key in bh.list_prefix("folder/", cred):
    print(key)

# Lister en sachant si quelque chose a été laissé de côté
keys, tronque = bh.list_prefix_page("folder/", cred, max_keys=100)
if tronque:
    print("il y a plus de 100 objets sous folder/")

# Supprimer
bh.delete(uri, cred)
```

## Le listing est plafonné — il le dit

`list_prefix` renvoie **au plus `max_keys` clés** (1000 par défaut). C'est une
borne volontaire, pas un défaut : S3 pagine ses réponses et lister sans limite
un préfixe volumineux est rarement ce que veut l'appelant.

Ce qu'il ne sait pas faire, c'est vous dire si le plafond a été atteint. Une
réponse de 1000 clés est identique selon que le préfixe contient exactement 1000
objets ou cinquante mille — ce qui compte dès qu'un programme agit sur la liste
au lieu d'un humain qui la lit. Utilisez `list_prefix_page` quand la distinction
importe :

```python
keys, tronque = bh.list_prefix_page("logs/", cred, max_keys=500)
if tronque:
    ...  # il y a autre chose derrière ces 500
```

La fonction demande à S3 une clé au-delà du plafond puis indique si elle est
arrivée : le surcoût est d'une seule clé. `bucket-helper list` émet un
avertissement sur **stderr** quand un listing est tronqué (les clés restent sur
stdout, les pipelines ne changent pas) et `POST /list` renvoie `truncated` à
côté de `keys` et `count`.

## Lots, dossiers et taille des morceaux

`upload_many` et `download_many` prennent une liste de paires. Leurs noms comme l'ordre de leurs arguments sont ceux de sftp-helper : un lot écrit pour l'un tourne sur l'autre.

```python
bh.upload_many([("a.txt", "inbox/a.txt"), ("b.png", "inbox/b.png")], cred)
bh.download_many([("inbox/a.txt", "back/a.txt")], cred, overwrite=False)
```

Une seule barre de progression couvre tout le lot. Avec `overwrite=False`, un fichier déjà en place avec la même taille est sauté, ce qui fait d'un appel répété une copie incrémentale. Un dossier passé à `upload` monte récursivement sous le préfixe nommé par `s3_address`, sans ses entrées cachées. Dans l'autre sens, une adresse terminée par `/` passée à `download` rapatrie les objets de ce préfixe dans un dossier local. Aucun de ces deux appels n'efface de fichier en face.

Un gros objet voyage en morceaux, une requête chacun (S3 appelle cela un envoi multipart). bucket-helper dimensionne les morceaux de chacun :

| Ce qui fixe la taille | Règle |
|---|---|
| Taille de l'objet | au moins taille / 10 000, la limite de morceaux d'AWS S3 comme de MinIO |
| Débit mesuré | environ 10 s de transfert par morceau, 256 Mio au plus |
| Pas encore de mesure | les 8 Mio de boto3 |
| Bornes | de 5 Mio à 5 Gio |

Chaque requête paie la pause de cadence, de 0,3 à 1,5 s. Avec un morceau de 10 s, cette attente reste sous le dixième du transfert. Les morceaux partent l'un après l'autre sur le client unique que `get_client_s3` garde pour chaque jeu d'identifiants, si bien qu'un transfert n'ouvre pas de seconde connexion vers le serveur. Un fichier qui tient dans un morceau (8 Mio au moins) part en un seul `PutObject`. Un fichier vide devient un objet vide, ce qu'AWS admet (« from zero to 50 TB »).

## Reprise, nouvelles tentatives et SHA-256

`upload` et `download` suivent le modèle d'`os_helper.download_file`, avec les drapeaux de sftp-helper :

```python
bh.download("big/model.bin", "model.bin", cred, retries=3, sha256="9f86d08...")
bh.upload("model.bin", cred, "big/model.bin", resume=True)
```

| Drapeau | Défaut | Effet |
|---|---|---|
| `retries` | `3` | Tentatives supplémentaires après une erreur réseau, espacées d'une attente exponentielle tirée au hasard. Un refus, une clé absente ou un disque plein lèvent l'exception tout de suite. |
| `resume` | `True` | Un téléchargement continue son `<fichier>.part` ; un envoi réutilise les morceaux que S3 détient déjà pour cette clé. `False` repart de zéro. |
| `sha256` | aucun | SHA-256 attendu du fichier téléchargé. Un écart lève `ValueError` et jette le `.part`. |
| `overwrite` | `True` | `False` saute un fichier déjà en place à la bonne taille. |

Un téléchargement écrit dans `<fichier>.part`. Après une coupure, la tentative suivante demande les seuls octets manquants (`Range: bytes=N-`), dans le même appel ou dans un appel plusieurs jours après. L'ETag de l'objet, gardé dans `<fichier>.part.etag`, part en `If-Match`. Si l'objet a changé entre-temps, S3 refuse la plage : le téléchargement repart alors de zéro au lieu de coller deux versions. Le fichier terminé passe un contrôle de taille, ensuite de SHA-256 quand on en fournit un. Un renommage atomique lui donne enfin son nom définitif. `local_path` contient donc toujours un fichier complet.

Un envoi plus gros qu'un morceau part en multipart. Quand un appel s'arrête à mi-chemin, l'appel suivant pour la même clé retrouve l'envoi inachevé (`ListMultipartUploads`, `ListParts`). Chaque morceau stocké dont l'ETag égale le MD5 de la même tranche du fichier local est gardé ; les autres repartent. L'objet n'apparaît qu'au succès de la dernière étape (`CompleteMultipartUpload`).

## Exemple MinIO

```python
cred = {
    "s3_access_key": "minioadmin",
    "s3_secret_key": "minioadmin",
    "s3_bucket": "uploads",
    "s3_https": "http://minio.example.com:9000/uploads",
    "s3_endpoint_url": "http://minio.example.com:9000",
    "s3_use_path_style": "true",
    "s3_region": "us-east-1",  # MinIO accepte n'importe quelle région
}

bh.make_bucket("uploads", cred)
bh.upload("file.bin", cred, "file.bin")
```

## Stage-and-share avec `remote_tempfile`

Déposez un fichier généré sous une clé aléatoire unique, passez l'URL publique à un worker / webhook en aval et l'objet est supprimé à la sortie du bloc (même si le corps lève une exception) :

```python
import bucket_helper as bh
import requests

cred = bh.credentials("path/to/settings.yaml")

with bh.remote_tempfile(cred, ext="json", prefix="runs") as (s3_addr, public_url):
    bh.upload("payload.json", cred, s3_addr, content_type="application/json")
    # Passer l'URL à un service qui la consomme une fois.
    requests.post(
        "https://hook.example.com/process", json={"input_url": public_url}
    ).raise_for_status()
# L'objet n'existe plus ici, pas de nettoyage manuel.
```

## Exposition multi-surfaces

Les huit verbes de stockage — `upload`, `download`, `exists`, `list`,
`delete`, `make-bucket`, `tempfile`, `strip-path` — sont chacun joignables
de trois façons au-delà des fonctions Python elles-mêmes :

- **CLI** : `bucket-helper <sous-commande>`, construite avec click (installée par défaut).
- **HTTP FastAPI** : `uvicorn bucket_helper.api:app --host 0.0.0.0 --port 8000` (extra `[api]`).
- **MCP** : `bucket-helper-mcp` expose la même surface HTTP comme outils MCP
  pour tout hôte agentique compatible (extra `[mcp]`). Il sert l'API avec le
  point MCP `/mcp` sur `127.0.0.1:8006` ; `BUCKET_HELPER_HOST` et
  `BUCKET_HELPER_PORT` changent cette adresse.

Il n'y a qu'une seule ligne de commande, construite avec click : le jumeau
`bucket-helper-click` et l'implémentation argparse qu'il doublait ont disparu en
`v1.3.0` ; `bucket-helper-click <verbe>` s'écrit désormais
`bucket-helper <verbe>`. Ses huit noms de verbes sont ceux que la surface
FastAPI introspecte, si bien que les deux portes ne peuvent pas répondre
différemment.

`credentials` et `get_client_s3` restent réservées à la bibliothèque, à
dessein : l'une résout des secrets, l'autre rend un client boto3 vivant.
Aucune des deux n'a sa place derrière un endpoint HTTP.

Le catalogue exhaustif de ce qui déclenche la boîte à outils (formulations en
langage naturel, commandes, fonctions, indices d'adresse, règles SKIP
explicites) se trouve dans [TRIGGERS.md](https://github.com/warith-harchaoui/bucket-helper/blob/main/TRIGGERS.md).

### En tant que skill d'agent

`skills/bucket-helper/` empaquette bucket-helper comme **skill Claude** *et* skill
**OpenCode**, pour qu'un agent puisse s'en saisir à votre place. Voir
[`skills/README.md`](https://github.com/warith-harchaoui/bucket-helper/blob/main/skills/README.md) pour l'installer (liens
symboliques vers `~/.claude/skills/` et `~/.opencode/skills/`) et
[`TRIGGERS.md`](https://github.com/warith-harchaoui/bucket-helper/blob/main/TRIGGERS.md) pour le catalogue exhaustif des
déclencheurs — `scripts/check_triggers.py` maintient la description du skill
alignée dessus ; la suite de tests échoue si une capacité cesse d'être
nommée.

## Exemples CLI

```bash
bucket-helper upload      --config settings.yaml --input local.txt --key folder/uploaded.txt
bucket-helper exists      --config settings.yaml --key folder/uploaded.txt
bucket-helper download    --config settings.yaml --key folder/uploaded.txt --output back.txt
bucket-helper list        --config settings.yaml --prefix folder/
bucket-helper delete      --config settings.yaml --key folder/uploaded.txt
bucket-helper make-bucket --config settings.yaml --bucket new-bucket
bucket-helper tempfile    --config settings.yaml --ext json --prefix runs
bucket-helper strip-path  --config settings.yaml --address s3://my-bucket/path/to/obj
```

### Sortie JSON pour les scripts et les agents

Chaque commande imprime sa ligne simple par défaut. `--json` imprime à la place une enveloppe, le contrat que partagent les lignes de commande de la suite (`os_helper.envelope`) :

```bash
bucket-helper exists --config settings.yaml --key folder/uploaded.txt --json
# imprime, indenté : {"ok": true, "data": true, "error": null}
```

| Commande | `data` sous `--json` |
|---|---|
| `upload` | l'URI `s3://bucket/key` (le préfixe pour un dossier) |
| `download` | le chemin local écrit |
| `exists` | `true` ou `false` |
| `list` | `{"keys": [...], "truncated": false}` |
| `delete`, `make-bucket` | la clé, le nom du bucket |
| `strip-path` | la clé |
| `tempfile` | `{"s3_address": ..., "public_url": ...}`, en JSON même sans `--json` |

`ok` dit que la commande a tourné, pas que la réponse est oui. Un échec sous `--json` imprime `{"ok": false, "data": null, "error": {"type": ..., "message": ...}}`. Dans les deux modes, un échec venu de l'extérieur du code (un fichier, le réseau, un refus du stockage) imprime une ligne `Error: ...` sur stderr, sans trace d'appels. `exists` répond comme `grep`, avec le code 0 pour un objet présent, 1 pour un objet absent, 2 quand la vérification elle-même a échoué.

## Serveur HTTP

```bash
# Sert HTTP (les credentials par défaut viennent de BUCKET_HELPER_CONFIG)
BUCKET_HELPER_CONFIG=$PWD/settings.yaml uvicorn bucket_helper.api:app --host 0.0.0.0 --port 8000
# → Swagger UI sur http://localhost:8000/docs
```

Les identifiants peuvent aussi être passés en form-fields multipart par
requête (`s3_access_key` / `s3_secret_key` / `s3_bucket` / `s3_https` / …).

Routes : `GET /health`, puis un `POST` par verbe (`/upload`, `/download`,
`/delete`, `/exists`, `/list`, `/make-bucket`, `/tempfile`, `/strip-path`),
tous en champs de formulaire. Chacun répond en JSON sauf `/download`, qui renvoie
le fichier en flux. Une adresse `s3://` mal formée, un identifiant manquant ou
une clé de `/download` terminée par `/` donnent 400. Un `/download` d'une clé
qui ne contient aucun objet donne 404. Tout autre échec côté S3 donne 502.

## Docker

```bash
docker build -t bucket-helper .
docker run --rm -p 8000:8000 \
  -e BUCKET_HELPER_CONFIG=/config/settings.yaml \
  -v $PWD/settings.yaml:/config/settings.yaml:ro \
  bucket-helper
```

Ou via Compose, qui porte pour vous le port, le montage des identifiants et une
sonde de santé — et, derrière `--profile dev`, un MinIO local à qui parler :

```bash
docker compose up --build
docker compose --profile dev up --build
```

Voir aussi : [TRIGGERS.md](https://github.com/warith-harchaoui/bucket-helper/blob/main/TRIGGERS.md) (ce qui invoque la boîte à outils) et
[GUI.md](https://github.com/warith-harchaoui/bucket-helper/blob/main/GUI.md) (plan produit visuel ; aucune GUI n'est livrée, bucket-helper est de la plomberie de stockage objet distant).

## Auteur

 - [Warith HARCHAOUI](https://linkedin.com/in/warith-harchaoui)

## Remerciements

Remerciements chaleureux à [Mohamed Chelali](https://mchelali.github.io) et [Bachir Zerroug](https://www.linkedin.com/in/bachirzerroug) pour nos échanges fructueux.

## Licence

Ce projet est distribué sous licence BSD-3-Clause ; voir le fichier [LICENSE](https://github.com/warith-harchaoui/bucket-helper/blob/main/LICENSE) pour les détails.
