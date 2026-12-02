# Dolibarr Automator

Plan de contrôle pour préparer et suivre des instances Dolibarr. Ce dépôt fait tourner l'API, le worker et l'agent local sur une seule machine de développement.

## Risques

- La perte de `DOLI_SECRET_KEY` rend illisibles les mots de passe déjà enregistrés. La clé locale est générée dans `.env`, qui n'est pas versionné.
- Un échec de déploiement efface le répertoire partiel de l'instance. Si cet effacement échoue, l'instance reste en erreur et les fichiers restent sur le disque : il faut les examiner avant de relancer.
- Une seule tâche active est admise par instance. Deux workers qui redémarrent en même temps peuvent reprendre une tâche déjà en cours. Ce démarrage lance un seul worker dans le processus de l'API.
- Le script d'agent refuse de détruire une instance dont le manifeste est `running`. Une mise à jour ou une restauration interrompue après coup demande une vérification des fichiers.
- Les journaux passent par un filtre qui retire les mots de passe. Les fichiers `secrets.env` et la clé privée du certificat restent sur disque en mode `0600`.
- Le battement de cœur fait confiance aux chiffres envoyés par l'agent du serveur. `Sonder` ne mesure le disque que pour le driver `local`.
- Les jetons publiés `dev-admin-token` et `dev-operator-token` sont refusés dans tous les environnements. Le premier démarrage écrit des jetons aléatoires dans `.env`. L'API n'écoute que sur `127.0.0.1`.
- Le rôle PostgreSQL local `ubuntu` est superutilisateur, joignable par le socket du système. Il ne faut pas l'exposer sur le réseau.
- Le driver `ssh` est enregistrable, mais aucune commande distante n'est exécutée. La forme de la commande `ssh` est testée, pas lancée.
- Le script local n'installe pas Dolibarr, ne recharge pas nginx et ne demande pas de certificat public. Il écrit un plan : script SQL, vhost, certificat auto-signé, liste de modules et fichier de secrets.

## Décisions

Ces choix rendent l'environnement exécutable. Ils se changent si le produit doit partir dans une autre direction.

| Sujet | Choix |
| --- | --- |
| API | Python 3.12, FastAPI, SQLAlchemy |
| Données | PostgreSQL 16 |
| File de tâches | Table `tasks`, verrou `FOR UPDATE SKIP LOCKED` |
| Agent | `scripts/deploy_instance.py`, lancé en local |
| Secrets | Fernet, avec la clé dans l'environnement |
| Accès | Deux jetons : `admin` et `operator` |
| Interface | Une page statique servie par l'API |

## Architecture

```text
Navigateur ou client HTTP
        |
        v
FastAPI  ----  PostgreSQL (serveurs, instances, tâches, événements, sauvegardes)
        |
        +---- worker dans le même processus
                    |
                    v
          scripts/deploy_instance.py
                    |
                    v
          var/data/instances/<domaine>/
```

Les opérations longues créent une tâche et répondent tout de suite. Le worker prend la tâche, écrit la progression, puis marque l'événement comme réussi ou échoué. Rejouer la même requête avec le même en-tête `Idempotency-Key` renvoie la tâche déjà créée.

## Modèle

- `servers` : nom, hôte, utilisateur SSH, port, driver (`local` ou `ssh`), état, charge, disque libre, nombre d'instances. La clé privée SSH est chiffrée et n'est jamais renvoyée.
- `instances` : client, domaine, version, état, modules, nom de base. Les mots de passe admin et base sont chiffrés.
- `tasks` : type, statut, progression, clé d'idempotence, nombre d'essais. Une seule tâche `queued` ou `running` par instance.
- `events` et `event_logs` : action, auteur, statut, horodatage et lignes de journal filtrées.
- `backups` : identifiant, emplacement relatif, taille, statut.

États d'une instance : `provisioning`, `running`, `stopped`, `suspended`, `error`. Une instance en erreur se relance avec `POST /api/instances/{id}/retry`.

## Démarrage

```bash
bash scripts/cloud-agent-install.sh
bash scripts/cloud-agent-start.sh
```

L'API écoute sur `127.0.0.1:8000`. Les jetons locaux sont dans `.env`, créé au premier démarrage. L'interface est sur `/`. Les routes sont sous `/api` et le schéma interactif est sur `/docs`.

```bash
.venv/bin/pytest
```

## Agent local

`scripts/deploy_instance.py` connaît `provision`, `start`, `stop`, `suspend`, `update`, `backup`, `restore`, `install-modules` et `destroy`. Les mots de passe arrivent par `DOLI_INSTANCE_ADMIN_PASSWORD` et `DOLI_INSTANCE_DB_PASSWORD`, jamais par les arguments. Relancer une commande déjà appliquée se termine sans changer les fichiers. `DOLI_FAIL_STEP` n'est honoré que lorsque `DOLI_ENV=test`.
