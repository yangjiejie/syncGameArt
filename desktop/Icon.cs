using Avalonia;
using Avalonia.Controls;
using Avalonia.Media;
using Shape = Avalonia.Controls.Shapes.Path;

namespace Mygit;

public class Symbol : Viewbox
{
    static string GeometryFor(string name) => name switch
    {
        "cube"=>"M12,2 L21,7 21,17 12,22 3,17 3,7 Z M3,7 L12,12 21,7 M12,12 L12,22 M7.5,4.5 L16.5,9.5",
        "layers"=>"M12,3 L22,8 12,13 2,8 Z M2,12 L12,17 22,12 M2,16 L12,21 22,16",
        "delta"=>"M5,6 L19,6 M15,2 L19,6 15,10 M19,18 L5,18 M9,14 L5,18 9,22",
        "download"=>"M12,3 V15 M7,10 L12,15 17,10 M3,14 V20 H21 V14",
        "history"=>"M3,11 A9,9 0 1 1 5,18 M3,4 L3,11 9,11 M12,7 L12,12 15,14",
        "folder"=>"M2,7 Q2,5 4,5 H9 L12,8 H20 Q22,8 22,10 V18 Q22,20 20,20 H4 Q2,20 2,18 Z M3,10 H21",
        "file"=>"M5,3 H14 L19,8 V21 H5 Z M14,3 V8 H19 M8,12 H16 M8,16 H14",
        "eye"=>"M2,12 Q12,-3 22,12 Q12,27 2,12 Z M9,12 A3,3 0 1 0 15,12 A3,3 0 1 0 9,12",
        "settings"=>"M3,7 H6 M10,7 H21 M3,17 H14 M18,17 H21 M6,7 A2,2 0 1 0 10,7 A2,2 0 1 0 6,7 M14,17 A2,2 0 1 0 18,17 A2,2 0 1 0 14,17",
        "search"=>"M3,10 A7,7 0 1 0 17,10 A7,7 0 1 0 3,10 M15,15 L21,21",
        "copy"=>"M9,8 H21 V21 H9 Z M15,5 V3 H3 V16 H6",
        "refresh"=>"M20,10 A8,8 0 0 0 5,8 M20,4 V10 H14 M4,14 A8,8 0 0 0 19,16 M4,20 V14 H10",
        "undo"=>"M3,9 H13 C23,9 23,19 13,19 H9 M8,4 L3,9 8,14",
        "delete"=>"M3,6 H21 M6,6 L7,21 H17 L18,6 M9,6 V3 H15 V6 M10,10 V17 M14,10 V17",
        "right"=>"M5,12 H19 M14,7 L19,12 14,17",
        "plus"=>"M5,12 H19 M12,5 V19",
        "tick"=>"M4,12 L9,17 20,6",
        _=>"M5,5 L19,19 M5,19 L19,5"
    };
    public Symbol() { Width=Height=17; }
    string _kind="cube",_color="#50617B";
    public string Kind { get=>_kind;set{_kind=value;Draw();} }
    public string Ink { get=>_color;set{_color=value;Draw();} }
    void Draw()
    {
        Child=new Shape{Data=Geometry.Parse(GeometryFor(Kind)),Width=24,Height=24,Stroke=Brush.Parse(Ink),
            StrokeThickness=1.85,StrokeJoin=PenLineJoin.Round,StrokeLineCap=PenLineCap.Round};
    }
}
