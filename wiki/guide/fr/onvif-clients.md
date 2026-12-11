---
title: Ajouter à un client
description: Ajouter une copie à un client ONVIF par son adresse IP, le compte que demande chaque sortie, ce que le client voit ensuite, et lire son flux en RTSP.
order: 2
---

## Avant d'ajouter {#before-you-add}

- La copie doit avoir une sortie `onvif` et une adresse `ip` sur le même réseau local que le client.
- Gardez l'heure de l'hôte juste (NTP) : les clients ONVIF peuvent vérifier l'heure de la caméra.
- En [mode proxy](proxy-mode.md), retirez d'abord de chaque client la vraie caméra s'il la lisait en direct : la copie
  tient la seule session RTSP de chaque flux.

## Ajouter par adresse IP {#add-by-ip}

1. Dans le client, ajoutez une caméra ONVIF par son adresse : celle de la copie, ONVIF sur le port 80.
2. Donnez le compte de la copie :
    - en mode par défaut ou copie : l'utilisateur `cams` et le mot de passe de `secrets/NOM_OUTPUT_PASSWORD` ;
    - en mode proxy : le compte de la vraie caméra.

La copie demande ce compte pour ONVIF comme pour RTSP : le client doit le garder pour les deux. Voir
[Le compte des sorties](#output-account).

Cams ne fait pas de WS-Discovery : une copie n'apparaît pas toujours seule dans la recherche du client, l'ajout par
adresse IP marche toujours.

Des clients essayés pour de vrai, avec leurs étapes, sont décrits dans [Cas testés](tested-setups.md).

## Ce que le client voit {#what-the-client-sees}

- **Le nom** : en mode par défaut ou copie, la copie s'annonce `cams-NOM`, fabricant `Moonie-Cams`, modèle `Cams`,
  le même nom que `docker ps` et `just logs`. En mode proxy, le client voit le modèle et le micrologiciel de la vraie
  caméra, avec l'adresse et la MAC de la copie.
- **Les flux** : chaque flux est un profil ONVIF. Avec `source_sub`, le client a aussi un flux de basse qualité.
- **La taille, la cadence et le débit** : ceux du flux réel quand il tourne, sinon les valeurs `size`, `fps` et
  `bitrate` de la caméra. Un flux MJPEG réencodé est limité à 10 images par seconde et 600 kbit/s par défaut.
- **Hors ligne** : quand la vraie caméra tombe, la copie s'éteint aussi, et le client la voit déconnectée plutôt
  qu'en ligne sans image. Voir [Le miroir d'état](state-mirror.md).

Certains clients gardent les valeurs d'un profil vues à l'ajout. Si les flux, la taille ou le débit changent, retirez
la caméra du client et ajoutez-la de nouveau. Voir [Dépannage](troubleshooting.md#cached-profile-values).

## Le compte des sorties {#output-account}

Chaque sortie demande le compte de la copie : l'utilisateur `cams` (ou `output_user`) et le mot de passe de
`secrets/NOM_OUTPUT_PASSWORD`, ou le compte de la vraie caméra en mode proxy.

| Sortie | Comment le client donne le compte |
|---|---|
| ONVIF | WS-Security ou HTTP Digest, comme avec une vraie caméra ONVIF |
| RTSP | dans l'adresse, `rtsp://cams:MOT_DE_PASSE@IP:554/NOM` |
| MJPEG, HLS, image fixe | HTTP Basic ou Digest : les champs utilisateur et mot de passe du client, ou l'adresse `http://cams:MOT_DE_PASSE@IP/api/stream.mjpeg?src=NOM` |
| WebRTC | HTTP Basic ou Digest sur l'échange de départ ; l'image ne passe qu'après |

Sans compte, une copie répond seulement aux appels ONVIF que la norme ouvre à tous (l'heure, les services, le nom
d'hôte) : un client s'en sert pour régler son horloge avant de s'identifier.

Pour un client qui ne sait pas du tout s'identifier (une image MJPEG dans une page d'affichage), `output_auth: false`
sur cette caméra rouvre ONVIF, MJPEG, HLS, WebRTC et l'image fixe à tout le réseau local ; RTSP garde son compte. Le
rendu le signale par un avertissement à chaque fois. Ne le faites que sur un réseau où seuls des appareils de
confiance arrivent.

## Mettre à jour une installation {#upgrade-output-auth}

Avant cette version, ONVIF et les sorties HTTP ne demandaient aucun compte. Avant de relancer les copies :

1. Créez `secrets/NOM_OUTPUT_PASSWORD` pour chaque caméra qui n'en avait pas, même si elle n'a que des sorties
   MJPEG, HLS ou WebRTC. Sans ce fichier, Docker Compose ne démarre pas la copie.
2. Dans chaque client ONVIF (enregistreur, intégration ONVIF de Home Assistant, ONVIF Device Manager), vérifiez que
   la caméra a bien l'utilisateur `cams` et le mot de passe de `secrets/NOM_OUTPUT_PASSWORD` (en mode proxy, le compte
   de la vraie caméra). Un client qui donnait déjà ce compte pour RTSP n'a rien à changer. Sinon, modifiez la caméra
   dans le client, ou retirez-la et ajoutez-la de nouveau avec ce compte. Dans Home Assistant : Paramètres > Appareils
   et services > ONVIF > la caméra > Reconfigurer.
3. Donnez le même compte à chaque client MJPEG, HLS, WebRTC ou image fixe : navigateur, carte de tableau de bord,
   enregistreur.
4. Relancez les copies, puis vérifiez dans chaque client que l'image revient.

## Lire le flux en RTSP {#read-over-rtsp}

Un client RTSP lit la copie sans passer par ONVIF :

- en mode par défaut ou copie, `rtsp://cams:MOT_DE_PASSE@198.51.100.20:554/NOM` (`NOM_sub` pour le petit flux) ;
- en mode proxy, avec le compte de la vraie caméra, ou par ONVIF pour avoir aussi le pan-tilt et les événements. Voir
  [Le mode proxy](proxy-mode.md).
