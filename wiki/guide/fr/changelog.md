---
title: Journal des versions
description: Ce qui change à chaque version de Cams, de la plus récente à la plus ancienne, et ce qu'il faut faire en mettant à jour.
order: 8
---

Chaque version liste ce qui change pour vous, la plus récente en premier. Avant de mettre à jour, lisez les
**changements incompatibles** de chaque version entre la vôtre et la nouvelle : chacun dit ce qu'il faut faire. Les
étapes de la mise à jour elles-mêmes sont dans [Mettre à jour](getting-started.md#update).

## Pas encore publié {#unreleased}

### Corrections {#unreleased-fixed}

- Mise à jour de sécurité de la compilation de go2rtc : il est désormais compilé avec Go 1.26.12, qui corrige des
  failles dans le code utilisé par son API web.
- Mise à jour de sécurité de la bibliothèque HTTP du proxy ONVIF (urllib3 2.8.1) : une caméra compromise ne peut plus
  épuiser la mémoire du proxy ni le bloquer avec une réponse piégée.
- Mise à jour de sécurité de la bibliothèque YAML qui lit `cameras.yaml` (PyYAML 6.0.5).

## 2.1.1 - 2026-12-20 {#v2-1-1}

### Corrections {#v2-1-1-fixed}

- En mode proxy, une caméra dont l'utilisateur du compte est rangé dans `secrets/` (`${NOM_SOURCE_USER}` dans
  `source`) démarre à nouveau : son proxy ONVIF recevait un utilisateur vide et s'arrêtait aussitôt. Générez à
  nouveau, puis lancez `up -d`.
- En mode proxy, le proxy ONVIF lit ses fichiers secrets en mode 0600 appartenant à un autre utilisateur, comme le
  conseille le guide ; il s'arrêtait sur `cannot be read`. Générez à nouveau, puis lancez `up -d`.

## 2.1.0 - 2026-12-11 {#v2-1-0}

Cette version porte un numéro de version mineure, mais elle contient des changements incompatibles : lisez-les avant
de mettre à jour.

### Changements incompatibles {#v2-1-0-breaking}

- Une seule image, `ghcr.io/lunacreatoris/moonie-cams`, remplace les cinq images de la 2.0.0, et le service
  `cams-webhook` et son volume `state` disparaissent. Générez à nouveau, retirez `CAMS_WEBHOOK_NETWORK` de `.env` (il
  ne sert plus, le rendu le signale), vérifiez que le réseau de chaque caméra joint l'adresse du webhook, puis lancez
  `docker compose --env-file .env -f generated/compose.yml up -d --remove-orphans` (ou `just up`). Voir
  [Passer à la version 2.1](getting-started.md#upgrade-2-1).
- Un jeton de webhook est refusé en `http://` simple. Passez le webhook en `https://`, ou, seulement pour un point
  d'arrivée dont vous maîtrisez le chemin, mettez `CAMS_WEBHOOK_INSECURE=true` dans `.env`, puis générez à nouveau.

### Nouveautés {#v2-1-0-new}

- Chaque sentinelle envoie elle-même au webhook les alertes de mise en ligne et de coupure de sa caméra, seulement si
  `CAMS_WEBHOOK_URL` est renseigné. `CAMS_WEBHOOK_URL`, `CAMS_WEBHOOK_ON_START` et `secrets/CAMS_WEBHOOK_TOKEN`
  fonctionnent comme avant.
- Le rendu prévient quand le webhook est en `http://` simple.
- Pour les contributeurs : `just image` construit l'image depuis les sources, et `just roles-check` vérifie que chaque
  conteneur ne lance que son propre rôle.

### Corrections {#v2-1-0-fixed}

- L'alerte du webhook est envoyée par un processus sans privilège ni capacité, jamais en root.
- Un `CAMS_WEBHOOK_URL` mal formé arrête le rendu avec une erreur claire, au lieu de faire redémarrer la sentinelle en
  boucle, ce qui empêchait la copie de jamais s'éteindre.
- Chaque alerte du webhook abandonne après 10 secondes au total, et ignore les réglages de proxy de l'environnement.

## 2.0.0 - 2026-12-11 {#v2-0-0}

### Changements incompatibles {#v2-0-0-breaking}

- Chaque sortie d'une copie demande désormais son compte : RTSP comme avant, et maintenant ONVIF, MJPEG, HLS, WebRTC
  et l'image fixe. Avant de mettre à jour, créez `secrets/NOM_OUTPUT_PASSWORD` pour chaque caméra qui a une sortie,
  même si elle n'a que des sorties MJPEG, HLS ou WebRTC (sans ce fichier, la copie ne démarre pas). Donnez ensuite
  l'utilisateur `cams` et ce mot de passe à chaque client. En mode proxy, les clients utilisent le compte de la vraie
  caméra : il n'y a rien à créer. Un client qui ne sait pas du tout se connecter demande `output_auth: false` sur sa
  caméra, seulement sur un réseau où ne viennent que des hôtes de confiance. Voir
  [Passer à la version 2.0](getting-started.md#upgrade-2-0) et
  [Mettre à jour une installation](onvif-clients.md#upgrade-output-auth).
- Deux pages du guide ont été renommées, et leurs ancres ont changé : `unifi-protect` est devenue
  [Ajouter à un client](onvif-clients.md), et `tapo-proxy` est devenue [Le mode proxy](proxy-mode.md). Mettez à jour
  vos favoris et les liens qui y mènent.

### Nouveautés {#v2-0-0-new}

- Les images sont publiées sur le registre de conteneurs de GitHub, pour amd64 et arm64. Le fichier compose généré et
  `tools/compose.yml` les récupèrent, et ne construisent depuis le dépôt que s'ils ne peuvent pas. Mettre à jour, c'est
  désormais `git pull`, générer, puis `up -d` : voir [Mettre à jour](getting-started.md#update).
- Déployer sans just : générez avec `tools/compose.yml`, puis lancez les copies avec Docker Compose, ou en stack
  Portainer depuis son éditeur web. just ne sert plus qu'aux contributeurs. Voir
  [Deux façons de déployer](getting-started.md#two-ways).
- Le guide a une section [Mettre à jour](getting-started.md#update) avec les notes de chaque version, et une page
  [Cas testés](tested-setups.md).

### Corrections {#v2-0-0-fixed}

- Une requête ONVIF vide et sans compte reçoit une demande de connexion, et non plus une erreur.
- En mode proxy, seuls les appels ONVIF que la norme laisse ouverts sont servis sans compte, et seulement sous leur
  forme simple. Une requête ONVIF signée est acceptée une seule fois, dans les 5 minutes. Le proxy ne relaie que les
  chemins ONVIF et ceux de la caméra.
- Une copie accepte une requête ONVIF signée une seule fois, dans les 5 minutes, et refuse une requête ONVIF de plus
  de 1 Mio.

## 1.0.1 - 2026-11-23 {#v1-0-1}

La première version publiée sur GitHub, sous la licence AGPL-3.0-or-later.

### Changements incompatibles {#v1-0-1-breaking}

- Le conteneur du webhook s'appelle désormais `<projet>-cams-webhook-1` au lieu de `cams-webhook`, où le projet est
  `COMPOSE_PROJECT_NAME` dans `.env` (`moonie-cams` par défaut). Tout ce qui joignait le conteneur par son ancien nom
  doit utiliser le nouveau. Les copies gardent leur nom `cams-NOM`.

### Nouveautés {#v1-0-1-new}

- Le réglage `COMPOSE_PROJECT_NAME`, pour faire tourner plusieurs stacks sur un même hôte Docker, par exemple une par
  réseau de caméras.

### Corrections {#v1-0-1-fixed}

- Deux stacks sur un même hôte Docker n'échouent plus sur « container name already in use ».

## 1.0.0 - 2026-11-23 {#v1-0-0}

La première version.

### Nouveautés {#v1-0-0-new}

- Cams transforme `cameras.yaml` en une copie go2rtc par caméra, chacune avec son propre conteneur et sa propre adresse
  sur le réseau local. Les mots de passe sont rangés dans des fichiers secrets.
- Entrées : RTSP et MJPEG. Sorties : ONVIF, RTSP, MJPEG, HLS, WebRTC et envoi RTMP. Une copie refuse une sortie dans
  le format même de son entrée.
- ONVIF annonce la vraie taille et la vraie fréquence d'images du flux, et chaque copie sa propre identité. Chaque
  caméra peut régler son `fps` (10 par défaut), son `bitrate` (600 kbit/s par défaut) et sa `size`.
- [Le mode copie](copy-mode.md) : une seule connexion à la source, partagée par toutes les sorties, et `just health`
  pour suivre chaque sortie.
- [Le mode proxy](proxy-mode.md) : l'ONVIF propre d'une caméra, pan-tilt et événements compris, partagé par plusieurs
  clients.
- [Le miroir d'état](state-mirror.md) : une copie s'éteint tant que sa caméra est hors ligne, et un webhook facultatif
  est prévenu de chaque changement.
- Les mots de passe des caméras peuvent contenir `@`, `^`, `:` et `/`. Le canal audio de retour reste coupé sauf avec
  `backchannel: true`.
- Le guide, en français et en anglais.
