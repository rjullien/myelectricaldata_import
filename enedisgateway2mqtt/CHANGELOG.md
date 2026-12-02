## 0.13.4.2 (2026-12-02)

- Add-on construit depuis le fork rjullien/myelectricaldata_import (adaptation Conso API V2 — l'API Enedis V5 de l'upstream abandonné est morte fin novembre 2026)
- Suppression de la liste `devices` et de `udev` : inutiles pour une application purement réseau, ils déclenchaient la destruction/re-création du conteneur toutes les 2 heures par le supervisor (violation d'accès aux disques de l'hôte)
- Build local garanti (pas de clé `image:`) : le code embarqué est exactement celui du fork épinglé
