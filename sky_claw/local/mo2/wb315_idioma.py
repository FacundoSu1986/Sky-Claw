"""Huellas de las 27 tablas EN contrastadas con recursos previos independientes.

No se incorporan los archivos de juego. El BSA de Survival Mode se valida
por separado con el inventario preexistente de wb315_copia.RECURSOS.
"""

from __future__ import annotations

INTERFAZ = "Skyrim - Interface.bsa"

BSA_INGLES: dict[str, tuple[str, dict[str, str]]] = {
    INTERFAZ: (
        "5c8d5275eeaaa87eec84c893da8dc3bf977e0197eba86560bb0d1dc651432957",
        {
            "dawnguard_english.dlstrings": "8a790c18eb0461d7003e043d435c78d2c514a267d07aa07486584b7cfe949f4a",
            "dawnguard_english.ilstrings": "12ab13a8dcc50198768eb7ebb52bc5f990743c154ddcaa05b98a3bba56bb6ad5",
            "dawnguard_english.strings": "08f3735216d27d0d9247447d1b89cb0ba2237a521d8ddaa306cc0718d1f50103",
            "dragonborn_english.dlstrings": "d6d7766a07847c75edc39ef26be521198e4e16219ed116e993adea4d6c8d4ae4",
            "dragonborn_english.ilstrings": "18c25a6b489a4cadef1e7bbfe1e86fe105d6f7eaff2c5b62bc6e88e20ff98059",
            "dragonborn_english.strings": "9c585d9f5cac6af9db781e8ac07f12153d1b0e3bb072adb7907f5748f770d84f",
            "hearthfires_english.dlstrings": "678cc605d1827d40f75ff931d7c0473f230df62a3500a99f34b8f8ca687e3868",
            "hearthfires_english.ilstrings": "a990d0768ea57472a5740f30c60f169bf001d598b7dfcd34bf2cb0fa89b8e51f",
            "hearthfires_english.strings": "d3de6e2a19bee10a1d2697ecef3aaaf9cde4fcb055effde8966bfb897082b094",
            "skyrim_english.dlstrings": "d0466dd4dda250cf04f32f3c2b0cb3156105c3b1a379c9e5934bd93b4c0c055f",
            "skyrim_english.ilstrings": "61562ba3f902288ffc00d7c2234968a2fcc301894cb43dafa054eaab6904db3a",
            "skyrim_english.strings": "9eba6de4d1cf9f71816c0571b3d407f54b4251f91386233dff6b666420e17405",
            "update_english.dlstrings": "0b817370717597bdc29977ba448f130124722afaaea9b69131c9803fdf3dfe26",
            "update_english.ilstrings": "d912113b89ece588f91547b2ee78884dd30e446029db9969b5fcb877dc3dab48",
            "update_english.strings": "929e5b652b734f8716087d1f366214a763620d0f01329a218c2cbd65e2dcfea7",
        },
    ),
    "_ResourcePack.bsa": (
        "83a241c400a8f41d289ce4d99c278926a3a4fcb72ed341e1ef7e983ad61d24f8",
        {
            "_resourcepack_english.dlstrings": "af5570f5a1810b7af78caf4bc70a660f0df51e42baf91d4de5b2328de0e83dfc",
            "_resourcepack_english.ilstrings": "af5570f5a1810b7af78caf4bc70a660f0df51e42baf91d4de5b2328de0e83dfc",
            "_resourcepack_english.strings": "f47c08ad297fea97a1eb7ae8f984f14b42b8d6629e5d564feba86119360b80e8",
        },
    ),
    "ccBGSSSE001-Fish.bsa": (
        "b865e8187bac934042ba0051121e6f8ba0cb9fef919a81f72b97dbb012dad7dc",
        {
            "ccbgssse001-fish_english.dlstrings": "6996baad7903411bc59c2add1ffec7c24b4a9c5921172a82f78495757c3b04fb",
            "ccbgssse001-fish_english.ilstrings": "af5570f5a1810b7af78caf4bc70a660f0df51e42baf91d4de5b2328de0e83dfc",
            "ccbgssse001-fish_english.strings": "7a2c8a4a0c5014c5d9069b22fb92fff96ed46e93962580a8dce0c1d1a685f5f0",
        },
    ),
    "ccBGSSSE025-AdvDSGS.bsa": (
        "7cbc4cb0e167236628a236059c4886ce0e089b661b3a612f012728a75fd468a3",
        {
            "ccbgssse025-advdsgs_english.dlstrings": "3d3f058c3c40be18aa455ff77b9b606a8b8006504f495d0140ba511029516398",
            "ccbgssse025-advdsgs_english.ilstrings": "915eec89d2e23b2c41b4fa9528be31b2a998801b2abc67c6d42d6db0b8f6a944",
            "ccbgssse025-advdsgs_english.strings": "518e23038eb3f0ba11f1856b8ced06b582d5c3278130909c5d5ff15e99df8b63",
        },
    ),
    "ccBGSSSE037-Curios.bsa": (
        "641aef57b1123cef59a78dde6fc3eeca796a858615b9655b098e283a8dc62aa6",
        {
            "ccbgssse037-curios_english.dlstrings": "dfcc433f43dd220ecea1ebc745fb44c758d2bf42b9eee09802300612f2c02cff",
            "ccbgssse037-curios_english.ilstrings": "af5570f5a1810b7af78caf4bc70a660f0df51e42baf91d4de5b2328de0e83dfc",
            "ccbgssse037-curios_english.strings": "4d3227fa05985e8ab95f4b019a2005dcb534ce41e76ba1ade1d5109be6853e85",
        },
    ),
}
