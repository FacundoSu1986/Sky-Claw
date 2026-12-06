using System;
using Mutagen.Bethesda;
using Mutagen.Bethesda.Plugins;
using Mutagen.Bethesda.Skyrim;
using Mutagen.Bethesda.Synthesis;

namespace RigPatcher;

/// <summary>
/// Patcher LOCAL del rig (no commiteado). Agrega un FormList por cada plugin
/// "Synthetic*" del load order, con un link a su FormID 0x800. El conjunto de
/// masters del plugin de salida pasa a ser todos esos plugins; con más de 254
/// el splitter de Synthesis tiene que partir la salida.
/// </summary>
public static class Program
{
    public static int Main(string[] args)
    {
        return SynthesisPipeline.Instance.Patch<ISkyrimMod, ISkyrimModGetter>(
            args: args,
            patcher: RunPatch,
            userPreferences: new UserPreferences());
    }

    public static void RunPatch(IPatcherState<ISkyrimMod, ISkyrimModGetter> state)
    {
        int i = 0;
        foreach (var listing in state.LoadOrder.ListedOrder)
        {
            var key = listing.ModKey;
            if (!key.Name.StartsWith("Synthetic", StringComparison.OrdinalIgnoreCase))
            {
                continue;
            }
            var lista = state.PatchMod.FormLists.AddNew($"Rig_Master_{i:D3}");
            lista.Items.Add(new FormLink<IFormListGetter>(new FormKey(key, 0x00000800)));
            i++;
        }
        Console.WriteLine($"RIGPATCHER_MASTERS={i}");
    }
}
