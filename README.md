# Asztali Rendszerfigyelő (`sysmon-desktop`)

Könnyűsúlyú, átlátszó, átkattintható asztali rendszerfigyelő Linuxra (Xfce / Ubuntu / Linux Mint / Debian), tálcaikonos vezérléssel:

<img width="305" height="369" alt="image" src="https://github.com/user-attachments/assets/97c613d1-b37d-4039-8902-a45a780788c6" />

 **CPU terhelés szálanként** (és összesítve),
- **CPU hőmérséklet** (együtt + magonként),
- **memória (RAM) állapot** (felhasznált, szabad és összes),
- **tálcaikon** (fehér chip ikon sötétzöld alapon) menüvel: elrejtés/megjelenítés, pozíció, áttetszőség, frissítési időköz, automatikus indítás, kilépés.

## Telepítés `.deb` csomagból (megosztáshoz)

Grafikusan: dupla kattintás a `dist/sysmon-desktop_1.0.0_all.deb` fájlon (GDebi / Szoftverkezelő).

Terminálból:
```bash
sudo apt install ./dist/sysmon-desktop_1.0.0_all.deb
```

Eltávolítás:
```bash
sudo apt remove sysmon-desktop
```

## `.deb` csomag újrafordítása (fejlesztéshez)

```bash
./build_deb.sh
```
A kész telepítő a `dist/sysmon-desktop_1.0.0_all.deb` helyen jön létre.

## Közvetlen futtatás és opciók

```bash
# Telepítés után bárhonnan:
sysmon-desktop

# Hasznos opciók:
sysmon-desktop --position top-left --opacity 0.65 --interval 2.0
sysmon-desktop --mode wallpaper --interval 3.0   # háttérképre rajzoló mód (ikonok alatt - erőforrás igényesebb megoldás)
sysmon-desktop --no-tray                         # tálcaikon nélkül
```

---

*Megjegyzés: A projekt AI-asszisztens segítségével, valós Linux/Xfce környezetben tesztelve készült.*
