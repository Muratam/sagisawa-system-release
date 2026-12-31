using Windows.Win32;
using Windows.Win32.System.Com;

namespace ComputerUse.Media;

/// <summary>COM のポインタを 1 つ持ち、決まった時点で離す。</summary>
sealed unsafe class Com<T>(T* pointer) : IDisposable where T : unmanaged, IComIID
{
    public T* P { get; private set; } = pointer;

    public Com<U> As<U>() where U : unmanaged, IComIID => Com.As<U>(P);

    public void Dispose()
    {
        if (P != null)
            ((IUnknown*)P)->Release();
        P = null;
    }

    public static implicit operator T*(Com<T> of) => of.P;
}

static unsafe class Com
{
    public static Com<U> As<U>(void* from) where U : unmanaged, IComIID
    {
        void* found;
        fixed (Guid* id = &U.Guid)
            ((IUnknown*)from)->QueryInterface(id, &found).ThrowOnFailure();
        return new((U*)found);
    }

    /// <summary>T の番号を渡すと作られる物を受け取る。</summary>
    public static Com<T> Make<T>(Maker make) where T : unmanaged, IComIID
    {
        void* found;
        fixed (Guid* id = &T.Guid)
            make(id, &found);
        return new((T*)found);
    }

    public delegate void Maker(Guid* id, void** found);
}
