---
name: rf-adr-generator
description: >
  Genera Architecture Decision Records (ADR) formales a partir de transcripciones (.vtt) o documentos técnicos. 
  Trigger: Cuando el usuario pida "generar ADR", "decisión de arquitectura", "Architecture Decision Record", o se detecten discusiones sobre diseño técnico en una transcripción.
license: Apache-2.0
metadata:
  author: gentleman-programming
  version: "1.0"
---

## When to Use

- Para documentar decisiones técnicas tomadas en reuniones grabadas.
- Cuando se necesite un registro histórico de por qué se eligió una tecnología o patrón.
- Al procesar transcripciones que contienen múltiples debates arquitectónicos.

## Critical Patterns

### 1. Procesamiento de VTT/Texto
- **Ignorar**: Timestamps e IDs de orador (ej: `00:01:59.334 --> 00:02:03.122`).
- **Extraer**: Nombre del orador de `<v NombreOrador>` y el contenido textual.
- **Identificar**: Contexto (problema), Decisión, Consecuencias (Positivas, Negativas, Neutrales) y Alternativas.

### 2. Estructura Nygard + Metadata
- Formato estándar de Michael Nygard.
- Metadata obligatoria: Fecha y Participantes.
- Estado: Propuesta | Aceptada | Rechazada | Deprecada | Superseded.

### 3. Consolidación vs. Separación
- **ADRs Separados**: Para decisiones independientes.
- **ADR Consolidado**: Para decisiones interrelacionadas (una principal con sub-decisiones).
- **Duda**: Preguntar al usuario si no es clara la separación.

### 4. Reglas de Oro
- **No inventar**: Usar `[Requiere clarificación]` si falta información técnica.
- **Alternativas**: Si no se discutieron, indicar "No se documentaron alternativas en la discusión".
- **Numeración**: Usar `[XXX]` como placeholder.

## Code Examples

### JSON Output (Contenedor)
```json
{
  "adrs": [
    {
      "number": "[XXX]",
      "title": "Uso de Redis para Caché de Sesiones",
      "date": "17/04/2026",
      "participants": ["Juan Pérez", "María García"],
      "status": "Aceptada",
      "context": "Latencia alta en el manejo de sesiones en BD relacional.",
      "decision": "Implementar Redis como store de sesiones distribuido.",
      "consequences": {
        "positive": ["Reducción de latencia", "Escalabilidad horizontal"],
        "negative": ["Nuevo componente de infraestructura"],
        "neutral": ["Cambio en configuración de middleware"]
      },
      "alternatives": [
        {
          "alternative": "Memcached",
          "reasonForRejection": "Redis ofrece persistencia opcional y tipos de datos más ricos."
        }
      ]
    }
  ]
}
```

### Markdown Output (Template)
```markdown
# [XXX]. [Título]

**Fecha**: [DD/MM/YYYY]
**Participantes**: [Nombres]

## Estado
[Estado]

## Contexto
[Problema o situación]

## Decisión
[Descripción técnica]

## Consecuencias
### Positivas
- ...
### Negativas
- ...
### Neutrales
- ...

## Alternativas Consideradas
1. **[Alt]**: [Razón]
```

## Commands

```bash
# No requiere comandos específicos, se activa por razonamiento sobre el input.
```

## Resources

- **Template**: Ver `BacklogBuilderAI/Prompts/Prompt-ADR-Generator.md` para el prompt original.
