# bash completion for agy-switch
_agy_switch() {
    local current=${COMP_WORDS[COMP_CWORD]} previous=${COMP_WORDS[COMP_CWORD-1]}
    local verbs="list use login add renew delete rename order auto group refresh watch protocol help version"
    local names
    names=$(agy-switch names 2>/dev/null)
    case $previous in
        --method) COMPREPLY=($(compgen -W "api-key gateway-key" -- "$current")); return ;;
        --group) COMPREPLY=($(compgen -W "$(agy-switch names --groups 2>/dev/null)" -- "$current")); return ;;
        --field) COMPREPLY=($(compgen -W "base_url=" -- "$current")); compopt -o nospace; return ;;
        --renew|use|renew|delete|rename|move) COMPREPLY=($(compgen -W "$names" -- "$current")); return ;;
    esac
    if [ "$COMP_CWORD" -eq 1 ]; then
        COMPREPLY=($(compgen -W "$verbs $names --help --version" -- "$current"))
        return
    fi
    case ${COMP_WORDS[1]} in
        login)
            [ "$COMP_CWORD" -eq 2 ] && COMPREPLY=($(compgen -W "start state input cancel" -- "$current"))
            [ "$COMP_CWORD" -gt 2 ] && COMPREPLY=($(compgen -W "--name --group --switch --renew --json" -- "$current")) ;;
        auto)
            COMPREPLY=($(compgen -W "on off 5-hour --group --json" -- "$current")) ;;
        group)
            [ "$COMP_CWORD" -eq 2 ] && COMPREPLY=($(compgen -W "use move --json" -- "$current"))
            [ "$COMP_CWORD" -gt 2 ] && [ "${COMP_WORDS[2]}" = use ] \
                && COMPREPLY=($(compgen -W "$(agy-switch names --groups 2>/dev/null)" -- "$current")) ;;
        add)
            COMPREPLY=($(compgen -W "--method --name --group --field --switch --json" -- "$current")) ;;
        list)
            COMPREPLY=($(compgen -W "--group --all-groups --refresh --json" -- "$current")) ;;
        order)
            COMPREPLY=($(compgen -W "$names --by-kind --group --json login gateway-key api-key" -- "$current")) ;;
        *)
            COMPREPLY=($(compgen -W "--json" -- "$current")) ;;
    esac
}
complete -F _agy_switch agy-switch
