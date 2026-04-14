#!/bin/bash

# Forzar a Git Bash a usar enlaces simbólicos nativos de Windows
export MSYS=winsymlinks:nativestrict

# Moverse a la raíz del repositorio sin importar desde dónde se ejecute el script
REPO_ROOT=$(git rev-parse --show-toplevel)
cd "$REPO_ROOT" || { echo "Error: no se pudo encontrar la raíz del repositorio."; exit 1; }

SKILLS_SRC="$REPO_ROOT/.agents/skills"
SKILLS_DST="$HOME/.claude/skills"

echo "--- Verificando directorios ---"
if [ ! -d "$SKILLS_SRC" ]; then
    echo "Error: no existe $SKILLS_SRC"
    exit 1
fi
if [ ! -d "$SKILLS_DST" ]; then
    echo "Error: no existe $SKILLS_DST"
    exit 1
fi

echo "--- Creando symlinks en $SKILLS_DST ---"
for skill_dir in "$SKILLS_SRC"/*/; do
    skill_name=$(basename "$skill_dir")
    ln -sfv "$SKILLS_SRC/$skill_name" "$SKILLS_DST/$skill_name"
done

echo ""
echo "--- Verificando ---"
for skill_dir in "$SKILLS_SRC"/*/; do
    skill_name=$(basename "$skill_dir")
    link="$SKILLS_DST/$skill_name"
    if [ -L "$link" ] && [ -d "$link" ]; then
        echo "OK  $skill_name -> $(readlink "$link")"
    else
        echo "FAIL  $skill_name"
    fi
done
