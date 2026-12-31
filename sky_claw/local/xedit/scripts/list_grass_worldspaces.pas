{
  list_grass_worldspaces.pas — xEdit Pascal script: worldspaces que generan pasto.

  Réplica del script comunitario "Worldspaces with Grass" para el pipeline de
  Pre-Cache Grass (NGIO, Stage 8 del SOP): la lista resultante alimenta la
  variable OnlyPregenerateWorldSpaces de GrassControl.ini — precachear solo
  donde hay pasto recorta horas de proceso.

  Algoritmo: un worldspace "tiene pasto" si algún LAND de sus celdas usa una
  landscape texture (LTEX) cuya version GANADORA define un Grass List (el
  contenedor 'Grasses' con al menos una entrada GNAM -> GRAS). Se consideran
  las capas BTXT/ATXT y el legacy VTEX.
  WinningOverride en LTEX/LAND/WRLD: lo que el motor (y NGIO) realmente ve.

  Nombres de elementos segun SSEEdit 4.1.5f (los anteriores devolvian nil y el
  scan daba cero mundos con pasto en Skyrim vanilla, sin ningun error):
    - el FormID de la LTEX es el campo 'Texture' del encabezado BTXT/ATXT;
    - los GNAM de una LTEX viven dentro del array 'Grasses';
    - el WRLD dueño del grupo World Children se obtiene con ChildrenOf: el
      contenedor de ese grupo es GRUP Top "WRLD", no el registro.

  Output (stdout via AddMessage, pipe-delimited — '|' es invalido en filenames
  de Windows; consumido por grass_analyzer.py, anclado por
  tests/test_grass_scripts_sync.py):

    WSGRASS|<FormID 8hex>|<EditorID del WRLD ganador>|<Plugin master del WRLD>
    WSNOGRASS|<FormID 8hex>|<EditorID del WRLD ganador>|<Plugin master del WRLD>

  Linea final (obligatoria — su ausencia = scan truncado; land_scanned=0 con
  load order cargado delata un scan roto):

    SUMMARY|grass_worldspaces=<N>|land_scanned=<M>|ltex_grass=<K>|no_grass_worldspaces=<J>

  NO se filtran test-worlds: el script reporta hechos; el filtro es de las
  capas superiores que arman el INI.

  Este script es READ-ONLY — jamas modifica un plugin cargado.
}
unit list_grass_worldspaces;

var
  slLtexCache: TStringList;   { 'FORMIDhex=1|0' — ¿la LTEX ganadora tiene Grasses? }
  slWorlds: TStringList;      { ordenada, 'FORMIDhex=EditorID~Plugin' — dedup por WRLD }
  slNoGrassWorlds: TStringList; { ordenada, 'FORMIDhex=EditorID~Plugin' — WRLD con flag No Grass }
  landScanned, ltexGrass: Integer;

function Initialize: Integer;
begin
  slLtexCache := TStringList.Create;
  slLtexCache.Sorted := True;
  slWorlds := TStringList.Create;
  slWorlds.Sorted := True;
  slNoGrassWorlds := TStringList.Create;
  slNoGrassWorlds.Sorted := True;
  landScanned := 0;
  ltexGrass := 0;
  Result := 0;
end;

{ ¿El WRLD ganador tiene activo el flag 'No Grass' en DATA - Flags? }
function WrldHasNoGrass(winWrld: IInterface): Boolean;
begin
  Result := GetElementNativeValues(winWrld, 'DATA - Flags\No Grass') <> 0;
end;

{ ¿La version ganadora de la LTEX define un Grass List con entradas?
  En SSEEdit 4.1.5f los GNAM repetibles son hijos del array 'Grasses', no de
  la LTEX: buscarlos como hijo directo daba siempre False. El GNAM directo
  queda como respaldo para builds que lo expongan asi. }
function LtexHasGrass(ltex: IInterface): Boolean;
var
  win, grasses: IInterface;
begin
  Result := False;
  win := WinningOverride(ltex);
  if not Assigned(win) then
    Exit;
  grasses := ElementByName(win, 'Grasses');
  if Assigned(grasses) and (ElementCount(grasses) > 0) then begin
    Result := True;
    Exit;
  end;
  Result := Assigned(ElementBySignature(win, 'GNAM'));
end;

{ Cache por FormID: los mismos LTEX se repiten en miles de LAND. }
function CachedLtexHasGrass(ltex: IInterface): Boolean;
var
  key: string;
  idx: Integer;
begin
  key := IntToHex(GetLoadOrderFormID(ltex), 8);
  idx := slLtexCache.IndexOfName(key);
  if idx >= 0 then begin
    Result := slLtexCache.ValueFromIndex[idx] = '1';
    Exit;
  end;
  Result := LtexHasGrass(ltex);
  if Result then begin
    slLtexCache.Add(key + '=1');
    Inc(ltexGrass);
  end else
    slLtexCache.Add(key + '=0');
end;

{ *e* si es una LTEX asignada; nil en cualquier otro caso. }
function AsLtex(e: IInterface): IInterface;
begin
  Result := nil;
  if Assigned(e) and (Signature(e) = 'LTEX') then
    Result := e;
end;

{ LTEX de una capa del LAND (Base Layer o Alpha Layer). En SSEEdit 4.1.5f el
  primer elemento de la capa es su encabezado BTXT/ATXT y el primer campo del
  encabezado ('Texture') es el FormID de la LTEX: se resuelve por indice y,
  como respaldo, por ruta. Las guardas de ElementCount evitan pedir un indice
  que no existe; la firma 'LTEX' evita tomar otro elemento como textura. }
function LayerTexture(layer: IInterface): IInterface;
var
  header: IInterface;
begin
  Result := nil;
  if not Assigned(layer) then
    Exit;
  if ElementCount(layer) > 0 then begin
    header := ElementByIndex(layer, 0);
    if Assigned(header) and (ElementCount(header) > 0) then
      Result := AsLtex(LinksTo(ElementByIndex(header, 0)));
  end;
  if not Assigned(Result) then
    Result := AsLtex(LinksTo(ElementByPath(layer, 'BTXT\Texture')));
  if not Assigned(Result) then
    Result := AsLtex(LinksTo(ElementByPath(layer, 'ATXT\Texture')));
end;

{ ¿Alguna capa de textura del LAND (BTXT/ATXT/VTEX legacy) tiene pasto? }
function LandHasGrass(land: IInterface): Boolean;
var
  layers, layer, tex: IInterface;
  i: Integer;
begin
  Result := False;
  layers := ElementByName(land, 'Layers');
  if Assigned(layers) then
    for i := 0 to ElementCount(layers) - 1 do begin
      layer := ElementByIndex(layers, i);
      tex := LayerTexture(layer);
      if Assigned(tex) and CachedLtexHasGrass(tex) then begin
        Result := True;
        Exit;
      end;
    end;
  { VTEX (legacy): lista plana de referencias a LTEX. }
  layers := ElementBySignature(land, 'VTEX');
  if Assigned(layers) then
    for i := 0 to ElementCount(layers) - 1 do begin
      tex := LinksTo(ElementByIndex(layers, i));
      if Assigned(tex) and CachedLtexHasGrass(tex) then begin
        Result := True;
        Exit;
      end;
    end;
end;

{ WRLD dueño del LAND: LAND vive en el grupo Temporary de su CELL exterior;
  se sube por contenedores hasta el grupo World Children (GroupType 1). El
  contenedor de ese grupo es GRUP Top "WRLD" (el WRLD y su grupo de hijos son
  hermanos): el registro dueño se pide con ChildrenOf. Devuelve nil si no se
  resuelve un WRLD (LAND huerfano) — el caller lo saltea. }
function WorldspaceOf(land: IInterface): IInterface;
var
  node, owner: IInterface;
begin
  Result := nil;
  node := GetContainer(land);
  while Assigned(node) do begin
    if (ElementType(node) = etGroupRecord) and (GroupType(node) = 1) then begin
      owner := ChildrenOf(node);
      if Assigned(owner) and (Signature(owner) = 'WRLD') then
        Result := owner;
      Exit;
    end;
    node := GetContainer(node);
  end;
end;

function Process(e: IInterface): Integer;
var
  wrld, winWrld: IInterface;
  key: string;
begin
  Result := 0;
  if Signature(e) = 'WRLD' then begin
    if not IsMaster(e) then
      Exit;
    key := IntToHex(GetLoadOrderFormID(e), 8);
    if slNoGrassWorlds.IndexOfName(key) >= 0 then
      Exit;
    winWrld := WinningOverride(e);
    if WrldHasNoGrass(winWrld) then
      slNoGrassWorlds.Add(key + '=' + EditorID(winWrld) + '~' + GetFileName(GetFile(MasterOrSelf(e))));
    Exit;
  end;

  if Signature(e) <> 'LAND' then
    Exit;
  { Una vez por record logico (mismo criterio que list_all_conflicts.pas). }
  if not IsMaster(e) then
    Exit;
  Inc(landScanned);

  wrld := WorldspaceOf(e);
  if not Assigned(wrld) then
    Exit;

  key := IntToHex(GetLoadOrderFormID(wrld), 8);
  { Short-circuit clave de perf: Tamriel queda confirmado tras pocos LAND y
    los ~30k restantes cortan aca sin escanear capas. }
  if (slWorlds.IndexOfName(key) >= 0) or (slNoGrassWorlds.IndexOfName(key) >= 0) then
    Exit;

  winWrld := WinningOverride(wrld);
  if WrldHasNoGrass(winWrld) then begin
    slNoGrassWorlds.Add(key + '=' + EditorID(winWrld) + '~' + GetFileName(GetFile(MasterOrSelf(wrld))));
    Exit;
  end;

  if not LandHasGrass(WinningOverride(e)) then
    Exit;

  { '~' como separador interno del value: '|' se reserva para el output y
    '=' lo usa el name=value del TStringList. }
  slWorlds.Add(key + '=' + EditorID(winWrld) + '~' + GetFileName(GetFile(MasterOrSelf(wrld))));
end;

function Finalize: Integer;
var
  i, sep: Integer;
  value: string;
begin
  { Emision diferida y ordenada por FormID: output deterministico. }
  for i := 0 to slWorlds.Count - 1 do begin
    value := slWorlds.ValueFromIndex[i];
    sep := Pos('~', value);
    AddMessage('WSGRASS|' + slWorlds.Names[i] + '|' +
               Copy(value, 1, sep - 1) + '|' +
               Copy(value, sep + 1, Length(value)));
  end;
  for i := 0 to slNoGrassWorlds.Count - 1 do begin
    value := slNoGrassWorlds.ValueFromIndex[i];
    sep := Pos('~', value);
    AddMessage('WSNOGRASS|' + slNoGrassWorlds.Names[i] + '|' +
               Copy(value, 1, sep - 1) + '|' +
               Copy(value, sep + 1, Length(value)));
  end;
  AddMessage('SUMMARY|grass_worldspaces=' + IntToStr(slWorlds.Count) +
             '|land_scanned=' + IntToStr(landScanned) +
             '|ltex_grass=' + IntToStr(ltexGrass) +
             '|no_grass_worldspaces=' + IntToStr(slNoGrassWorlds.Count));
  slLtexCache.Free;
  slWorlds.Free;
  slNoGrassWorlds.Free;
  Result := 0;
end;

end.
