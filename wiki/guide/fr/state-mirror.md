---
title: Le miroir d'état
description: Une copie s'éteint tant que sa caméra est hors ligne et revient seule avec elle.
order: 5
---

## Pourquoi {#why}

Sans miroir, une copie dont la caméra est éteinte continue de répondre en ONVIF, et un client la montre en ligne sans
image. Avec le miroir, tant que la vraie caméra est hors ligne, la copie ressemble à une caméra débranchée : ni ping,
ni ONVIF, ni RTSP. Elle revient seule avec la caméra.

## Comment ça marche {#how-it-works}

Chaque copie a une sentinelle à côté d'elle, `cam-NOM-mirror`.

- Toutes les 5 secondes, elle ouvre une connexion TCP vers la caméra et la referme aussitôt, sans ouvrir de session :
  certaines caméras n'en acceptent qu'une par flux.
- Après 3 échecs de suite, la copie se ferme ; après 2 réussites de suite, elle se rouvre.
- Fermée, la copie ignore tout paquet entrant, sauf ceux de la caméra elle-même, pour que la sentinelle et go2rtc la
  voient revenir.
- La sentinelle n'agit que dans le réseau de sa copie, jamais sur l'hôte ni sur une autre copie.

Chaque changement d'état est une ligne de journal :

```sh
just logs cam-NOM-mirror
```

## Le désactiver {#opt-out}

Mettez `mirror_state: false` sur une caméra pour garder sa copie toujours en ligne. C'est nécessaire pour une source
sans hôte à sonder (`ffmpeg:`, `exec:`) : `just render` le signale.

## Si une copie reste fermée {#stuck-closed}

Après un `docker compose stop` puis `start` d'une copie, sa sentinelle peut rester arrêtée. Lancez `just up`, qui la
redémarre et la remet à jour.

## Une alerte à chaque changement {#webhook}

Avec `CAMS_WEBHOOK_URL` renseigné dans `.env`, la sentinelle de chaque caméra envoie elle-même un POST JSON à
l'adresse HTTP de votre choix chaque fois que sa caméra passe hors ligne ou revient en ligne. Elle l'envoie depuis le
réseau de la caméra : cette adresse doit être joignable depuis ce réseau. Sa mise en place est dans la section
[Webhook support](https://github.com/LunaCreatoris/Moonie-Cams/blob/main/README.md#webhook-support) du README.

L'envoi lui-même est fait par un petit processus que la sentinelle lance au démarrage, sous l'utilisateur 65534
(nobody) et sans aucun droit particulier. S'il ne peut pas abandonner ses droits, il n'envoie rien et l'alerte reste
coupée ; s'il s'arrête, la sentinelle le relance. Dans les deux cas, la copie continue d'être ouverte et fermée
normalement.

La requête traverse le réseau des caméras, et tout appareil de ce réseau peut la voir. En `http://`, on peut y lire
l'adresse (dont le chemin sert souvent de secret), chaque changement et le jeton, et envoyer de fausses alertes.
Préférez `https://`. Sans jeton, `http://` reste accepté, avec un avertissement. Avec un jeton, `http://` est refusé,
au rendu comme par chaque sentinelle, sauf si vous indiquez `CAMS_WEBHOOK_INSECURE=true` dans `.env`, à réserver à
une adresse sur un réseau à part ou à un essai.

Le détail est dans la section
[State mirror](https://github.com/LunaCreatoris/Moonie-Cams/blob/main/README.md#state-mirror-a-copy-is-down-while-its-camera-is)
du README.
