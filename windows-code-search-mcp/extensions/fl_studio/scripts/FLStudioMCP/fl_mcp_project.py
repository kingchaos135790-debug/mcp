"""Bounded project and editor operations using Image-Line's MIDI scripting API."""

import math
import arrangement
import channels
import general
import mixer
import patterns
import plugins
import ui


def _index(x, lower, upper):
    if type(x) is not int or not lower <= x <= upper:
        raise ValueError("Index outside valid range")
    return x


def _editable():
    if not general.safeToEdit():
        raise RuntimeError("FL Studio is not currently safe to edit.")


def dispatch(action,p):
    if action=="project.inspect":
        return {"title":general.getProjectTitle(), "tempo":mixer.getCurrentTempo() / 1000,
                "pattern":patterns.patternNumber(), "pattern_count":patterns.patternCount(),
                "selected_channel":channels.channelNumber(1), "focused_form":ui.getFocusedFormCaption(),
                "playlist_focused":bool(ui.getFocused(2)), "changed":general.getChangedFlag(),
                "api_version":general.getVersion()}
    if action=="project.tempo":
        _editable()
        bpm=p["bpm"]
        if not isinstance(bpm,(int,float)) or isinstance(bpm,bool) or not math.isfinite(bpm) or not 20<=bpm<=400:
            raise ValueError("Tempo must be 20-400 BPM")
        # FL Studio's tempo API uses thousandths of a BPM in this controller.
        mixer.setCurrentTempo(round(bpm * 1000), False)
        return {"tempo":mixer.getCurrentTempo() / 1000}
    if action=="project.selectPattern":
        number=_index(p["pattern"],1,patterns.patternMax())
        patterns.jumpToPattern(number)
        if patterns.patternNumber()!=number: raise RuntimeError("Pattern did not change")
        return {"pattern":number,"name":patterns.getPatternName(number)}
    if action=="project.markers":
        _editable()
        markers=p["markers"]
        if not isinstance(markers,list) or not 1<=len(markers)<=32: raise ValueError("Use 1-32 markers")
        seen=set()
        for marker in markers:
            tick=_index(marker["ticks"],0,100_000_000)
            name=marker["name"]
            if tick in seen or not isinstance(name,str) or not 1<=len(name)<=80:
                raise ValueError("Invalid duplicate time or marker name")
            seen.add(tick)
        for marker in markers:
            arrangement.addAutoTimeMarker(marker["ticks"],marker["name"])
        return {"submitted":len(markers),"verify_playlist":True}
    if action=="project.focusChannel":
        channel=_index(p["channel"],0,channels.channelCount(True)-1)
        channels.selectOneChannel(channel,True)
        channels.showEditor(channel,1,True)
        return {"channel":channel,"name":channels.getChannelName(channel,True)}
    if action=="project.focusEffect":
        track=_index(p["track"],0,mixer.trackCount()-1)
        slot=_index(p["slot"],0,9)
        if not plugins.isValid(track,slot,True): raise ValueError("No effect in this slot")
        mixer.focusEditor(track,slot)
        return {"track":track,"slot":slot,"name":plugins.getPluginName(track,slot,False,True)}
    if action=="project.picker":
        category={"instrument":0,"effect":1}.get(p["kind"])
        if category is None: raise ValueError("Invalid picker category")
        if category==1:
            track=_index(p["track"],0,mixer.trackCount()-1)
            mixer.setTrackNumber(track)
        ui.showPicker(0,category)
        return {"picker":p["kind"],"inspect_ui":True}
    if action=="project.peaks":
        track=_index(p["track"],0,mixer.trackCount()-1)
        return {"track":track,"left":mixer.getTrackPeaks(track,0),"right":mixer.getTrackPeaks(track,1)}
    raise ValueError("Unsupported project action")
