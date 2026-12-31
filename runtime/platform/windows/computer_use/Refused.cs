using System.Text.Json;
using System.Text.Json.Serialization;

namespace ComputerUse;

/// <summary>断ったときの、頼まれた操作の状況。Stopped は始めていない、Done は済んだ、Unknown は届いたか分からない。電文では小文字で書く。</summary>
[JsonConverter(typeof(OutcomeNames))]
enum Outcome { Stopped, Done, Unknown }

sealed class OutcomeNames() : JsonStringEnumConverter<Outcome>(JsonNamingPolicy.CamelCase);

/// <summary>操作を断る。reason は runtime/computer_use/texts.py の ERRORS のキー。more は、そのまま応答に加える項目。</summary>
sealed class Refused(string reason, object? more = null, Outcome outcome = Outcome.Stopped) : Exception(reason)
{
    public object More { get; } = more ?? new { };
    public Outcome Outcome { get; } = outcome;
}
